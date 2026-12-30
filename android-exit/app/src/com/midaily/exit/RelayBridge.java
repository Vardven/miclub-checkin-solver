package com.midaily.exit;

import android.util.Base64;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.security.SecureRandom;
import java.util.Collections;

import javax.net.ssl.SNIHostName;
import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/**
 * 本地 TCP(127.0.0.1:2222) → Cloudflare Worker WebSocket 中继 → 服务器 sshd 的桥。
 *
 * 手机直连服务器时国内线路常在 SSH 认证后卡住（TCP 丢包），改走 wss://<worker>/relay
 * 之后由 Cloudflare 边缘转发到服务器 22/8443，稳定得多，而且不再依赖 PC。
 *
 * 用法：ssh 连 127.0.0.1:2222（本机端口），RelayBridge 收到连接后开一条 WebSocket 并原样转发字节。
 */
final class RelayBridge {

    static final int LOCAL_PORT = 2222;

    private static final Object LOCK = new Object();
    private static ServerSocket server;
    private static boolean running = false;
    private static volatile int targetPort = 22;
    /** 运行时中继配置（TunnelService 每轮重连前用 Cfg 里的值设置；默认取打包时注入的 BuildCfg）。 */
    private static volatile String relayHost = BuildCfg.RELAY_HOST;
    private static volatile String relayToken = BuildCfg.RELAY_TOKEN;

    private RelayBridge() {
    }

    /** 每次 ssh 重试时切换目标端口（22 / 8443）。 */
    static void setTargetPort(int port) {
        targetPort = port;
    }

    /** App 内改配置后无需重启 App：下一次 ssh 连接就会用新域名/口令。 */
    static void setRelay(String host, String token) {
        relayHost = host == null ? "" : host;
        relayToken = token == null ? "" : token;
    }

    static synchronized void ensureStarted() {
        if (running) return;
        running = true;
        Thread t = new Thread(new Runnable() {
            @Override
            public void run() {
                acceptLoop();
            }
        }, "exit-relay-accept");
        t.setDaemon(true);
        t.start();
    }

    static synchronized void stop() {
        running = false;
        ServerSocket ss = server;
        server = null;
        if (ss != null) {
            try {
                ss.close();
            } catch (Throwable ignored) {
            }
        }
    }

    private static void acceptLoop() {
        while (running) {
            ServerSocket ss = null;
            try {
                ss = new ServerSocket();
                ss.setReuseAddress(true);
                ss.bind(new InetSocketAddress("127.0.0.1", LOCAL_PORT));
                server = ss;
                while (running) {
                    final Socket local = ss.accept();
                    Thread h = new Thread(new Runnable() {
                        @Override
                        public void run() {
                            handle(local);
                        }
                    }, "exit-relay-conn");
                    h.setDaemon(true);
                    h.start();
                }
            } catch (Throwable t) {
                if (!running) break;
                try {
                    Thread.sleep(1000);
                } catch (InterruptedException e) {
                    break;
                }
            } finally {
                if (ss != null) {
                    try {
                        ss.close();
                    } catch (Throwable ignored) {
                    }
                }
            }
        }
    }

    private static void handle(final Socket local) {
        Ws ws = null;
        try {
            String path = "/relay?token=" + relayToken + "&port=" + targetPort;
            ws = Ws.connect(relayHost, 443, path);
            final Ws fws = ws;
            final Socket flocal = local;
            Thread up = new Thread(new Runnable() {
                @Override
                public void run() {
                    try {
                        InputStream in = flocal.getInputStream();
                        byte[] buf = new byte[16384];
                        int n;
                        while ((n = in.read(buf)) > 0) {
                            fws.sendBinary(buf, n);
                        }
                    } catch (Throwable ignored) {
                    }
                    try {
                        fws.close();
                    } catch (Throwable ignored) {
                    }
                }
            }, "exit-relay-up");
            up.setDaemon(true);
            up.start();

            OutputStream lo = local.getOutputStream();
            byte[] data;
            while ((data = ws.readMessage()) != null) {
                lo.write(data);
                lo.flush();
            }
        } catch (Throwable ignored) {
        } finally {
            if (ws != null) {
                try {
                    ws.close();
                } catch (Throwable ignored) {
                }
            }
            try {
                local.close();
            } catch (Throwable ignored) {
            }
        }
    }

    /** 极简 WebSocket 客户端（TLS + 二进制帧），只依赖 JDK/Android 自带 API。 */
    static final class Ws {
        private final SSLSocket sock;
        private final InputStream in;
        private final OutputStream out;
        private final Object wlock = new Object();
        private final SecureRandom rnd = new SecureRandom();
        private volatile boolean closed = false;

        private Ws(SSLSocket s) throws IOException {
            sock = s;
            in = s.getInputStream();
            out = s.getOutputStream();
        }

        static Ws connect(String host, int port, String path) throws IOException {
            SSLSocketFactory f = (SSLSocketFactory) SSLSocketFactory.getDefault();
            SSLSocket s = (SSLSocket) f.createSocket();
            s.connect(new InetSocketAddress(host, port), 15000);
            SSLParameters p = s.getSSLParameters();
            p.setEndpointIdentificationAlgorithm("HTTPS");
            try {
                p.setServerNames(Collections.singletonList(new SNIHostName(host)));
            } catch (Throwable ignored) {
            }
            s.setSSLParameters(p);
            s.setSoTimeout(0);
            s.startHandshake();
            Ws ws = new Ws(s);
            ws.handshake(host, path);
            return ws;
        }

        private void handshake(String host, String path) throws IOException {
            byte[] keyBytes = new byte[16];
            rnd.nextBytes(keyBytes);
            String key = Base64.encodeToString(keyBytes, Base64.NO_WRAP);
            String req = "GET " + path + " HTTP/1.1\r\n"
                    + "Host: " + host + "\r\n"
                    + "Upgrade: websocket\r\n"
                    + "Connection: Upgrade\r\n"
                    + "Sec-WebSocket-Key: " + key + "\r\n"
                    + "Sec-WebSocket-Version: 13\r\n"
                    + "\r\n";
            out.write(req.getBytes("US-ASCII"));
            out.flush();

            ByteArrayOutputStream hb = new ByteArrayOutputStream();
            while (true) {
                int c = in.read();
                if (c < 0) throw new IOException("ws handshake eof");
                hb.write(c);
                byte[] a = hb.toByteArray();
                int n = a.length;
                if (n >= 4 && a[n - 4] == '\r' && a[n - 3] == '\n' && a[n - 2] == '\r' && a[n - 1] == '\n') break;
                if (n > 65536) throw new IOException("ws handshake too large");
            }
            String head = new String(hb.toByteArray(), "ISO-8859-1");
            String first = head.split("\r\n", 2)[0];
            if (first.indexOf(" 101 ") < 0) throw new IOException("ws upgrade failed: " + first);
        }

        void sendBinary(byte[] data, int len) throws IOException {
            if (closed) throw new IOException("ws closed");
            synchronized (wlock) {
                ByteArrayOutputStream b = new ByteArrayOutputStream(len + 14);
                b.write(0x82);
                if (len < 126) {
                    b.write(0x80 | len);
                } else if (len < 65536) {
                    b.write(0x80 | 126);
                    b.write((len >> 8) & 0xff);
                    b.write(len & 0xff);
                } else {
                    b.write(0x80 | 127);
                    for (int i = 7; i >= 0; i--) b.write((int) (((long) len >> (8 * i)) & 0xff));
                }
                byte[] mask = new byte[4];
                rnd.nextBytes(mask);
                b.write(mask, 0, 4);
                byte[] head = b.toByteArray();
                out.write(head, 0, head.length);
                byte[] payload = new byte[len];
                for (int i = 0; i < len; i++) payload[i] = (byte) (data[i] ^ mask[i & 3]);
                out.write(payload, 0, len);
                out.flush();
            }
        }

        private void sendControl(int opcode, byte[] payload) throws IOException {
            synchronized (wlock) {
                ByteArrayOutputStream b = new ByteArrayOutputStream(payload.length + 8);
                b.write(0x80 | opcode);
                int len = payload.length;
                if (len < 126) {
                    b.write(0x80 | len);
                } else {
                    b.write(0x80 | 126);
                    b.write((len >> 8) & 0xff);
                    b.write(len & 0xff);
                }
                byte[] mask = new byte[4];
                rnd.nextBytes(mask);
                b.write(mask, 0, 4);
                byte[] head = b.toByteArray();
                out.write(head, 0, head.length);
                byte[] p = new byte[len];
                for (int i = 0; i < len; i++) p[i] = (byte) (payload[i] ^ mask[i & 3]);
                out.write(p, 0, len);
                out.flush();
            }
        }

        /** 读一条完整消息（自动拼接分片、回 pong）；连接关闭返回 null。 */
        byte[] readMessage() throws IOException {
            ByteArrayOutputStream acc = null;
            while (true) {
                int b0 = in.read();
                if (b0 < 0) return null;
                int b1 = in.read();
                if (b1 < 0) return null;
                int fin = b0 & 0x80;
                int opcode = b0 & 0x0f;
                boolean masked = (b1 & 0x80) != 0;
                long len = b1 & 0x7f;
                if (len == 126) {
                    int hi = in.read();
                    int lo = in.read();
                    if (hi < 0 || lo < 0) return null;
                    len = ((long) hi << 8) | (long) lo;
                } else if (len == 127) {
                    len = 0;
                    for (int i = 0; i < 8; i++) {
                        int c = in.read();
                        if (c < 0) return null;
                        len = (len << 8) | (long) c;
                    }
                }
                byte[] mask = null;
                if (masked) {
                    mask = new byte[4];
                    if (!readFully(mask)) return null;
                }
                if (len > 16L * 1024 * 1024) throw new IOException("ws frame too large");
                byte[] payload = new byte[(int) len];
                if (payload.length > 0 && !readFully(payload)) return null;
                if (mask != null) {
                    for (int i = 0; i < payload.length; i++) payload[i] ^= mask[i & 3];
                }
                if (opcode == 0x9) { // ping
                    try {
                        sendControl(0xA, payload);
                    } catch (Throwable ignored) {
                    }
                    continue;
                }
                if (opcode == 0xA) continue; // pong
                if (opcode == 0x8) { // close
                    close();
                    return null;
                }
                if (acc == null) acc = new ByteArrayOutputStream();
                acc.write(payload);
                if (fin != 0) return acc.toByteArray();
            }
        }

        private boolean readFully(byte[] buf) throws IOException {
            int off = 0;
            while (off < buf.length) {
                int n = in.read(buf, off, buf.length - off);
                if (n < 0) return false;
                off += n;
            }
            return true;
        }

        void close() {
            if (closed) return;
            closed = true;
            try {
                synchronized (wlock) {
                    out.write(new byte[]{(byte) 0x88, (byte) 0x80, 0, 0, 0, 0});
                    out.flush();
                }
            } catch (Throwable ignored) {
            }
            try {
                sock.close();
            } catch (Throwable ignored) {
            }
        }
    }
}
