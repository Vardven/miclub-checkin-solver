package com.midaily.exit;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.res.AssetManager;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;
import android.system.Os;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.List;

/**
 * Keeps the phone-side exit alive on its own:
 *  - starts bundled microsocks (SOCKS5 on 127.0.0.1:1080)
 *  - keeps a reverse SSH tunnel (VPS 127.0.0.1:10808 -> phone 1080), reconnecting on any failure
 * No external app required.
 */
public class TunnelService extends Service {

    public static final String ACTION_STOP = "com.midaily.exit.ACTION_STOP";
    private static final String CHANNEL_ID = "exit_tunnel";
    private static final int NOTIF_ID = 1;
    private static final String HOST = BuildCfg.HOST;
    private static final int[] PORTS = {22, 8443};
    private static final String KEY_ASSET = "id_ed25519";
    /** 有 RELAY_HOST 时：ssh 连本机 RelayBridge（127.0.0.1:2222），经 Cloudflare Worker 中继到服务器，不直连。 */
    private static final boolean USE_RELAY = BuildCfg.RELAY_HOST != null && BuildCfg.RELAY_HOST.length() > 0;

    private static volatile boolean active = false;
    private static volatile boolean stopRequested = false;

    private Thread worker;
    private Process microsocksProc;
    private Process sshProc;
    private PowerManager.WakeLock wakeLock;

    /** Soname required by the binaries -> packaged library file name in nativeLibraryDir. */
    private static final String[] LIBS = {
            "libandroid-glob.so", "libandroid-glob.so",
            "libandroid-support.so", "libandroid-support.so",
            "libcom_err.so.3", "libcom_err_3.so",
            "libcrypto.so.4", "libcrypto_4.so",
            "libgssapi_krb5.so.2", "libgssapi_krb5_2.so",
            "libk5crypto.so.3", "libk5crypto_3.so",
            "libkrb5.so.3", "libkrb5_3.so",
            "libkrb5support.so.0", "libkrb5support_0.so",
            "libldns.so", "libldns.so",
            "libresolv_wrapper.so", "libresolv_wrapper.so",
            "libssl.so.4", "libssl_4.so",
            "libz.so.1", "libz_1.so"
    };

    public static boolean isActive() {
        return active;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            NotificationChannel ch = new NotificationChannel(CHANNEL_ID, "签到出口", NotificationManager.IMPORTANCE_LOW);
            ch.setShowBadge(false);
            nm.createNotificationChannel(ch);
        }
        try {
            PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "midaily-exit:tunnel");
            wakeLock.setReferenceCounted(false);
        } catch (Throwable ignored) {
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            stopEverything();
            return START_NOT_STICKY;
        }
        try {
            startForeground(NOTIF_ID, buildNotification());
        } catch (Throwable ignored) {
        }
        if (wakeLock != null) {
            try {
                wakeLock.acquire();
            } catch (Throwable ignored) {
            }
        }
        active = true;
        // 每次 start 都确保隧道循环线程在跑（正常点「开启」、被系统冻结解冻后再点、或线程异常退出后都能自愈）
        if (worker == null || !worker.isAlive()) {
            stopRequested = false;
            worker = new Thread(new Runnable() {
                @Override
                public void run() {
                    loop();
                }
            }, "exit-tunnel-loop");
            worker.setDaemon(true);
            worker.start();
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        stopRequested = true;
        active = false;
        killProc(sshProc);
        killProc(microsocksProc);
        // 顺手清掉不属于本进程的孤儿（App 升级/进程被杀后遗留的 microsocks、libssh 会占着 1080 或 10808 转发）
        killByName("libssh.so");
        killByName("libmicrosocks.so");
        RelayBridge.stop();
        sshProc = null;
        microsocksProc = null;
        if (worker != null) {
            worker.interrupt();
            worker = null;
        }
        if (wakeLock != null) {
            try {
                if (wakeLock.isHeld()) wakeLock.release();
            } catch (Throwable ignored) {
            }
        }
        try {
            stopForeground(true);
        } catch (Throwable ignored) {
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void stopEverything() {
        stopRequested = true;
        active = false;
        killProc(sshProc);
        killProc(microsocksProc);
        killByName("libssh.so");
        killByName("libmicrosocks.so");
        RelayBridge.stop();
        sshProc = null;
        microsocksProc = null;
        if (worker != null) {
            worker.interrupt();
            worker = null;
        }
        try {
            stopForeground(true);
        } catch (Throwable ignored) {
        }
        stopSelf();
    }

    // ---------- tunnel loop ----------

    private void loop() {
        File files = getFilesDir();
        File libDir = new File(files, "rlibs");
        try {
            prepareLibs(libDir);
        } catch (Throwable t) {
            appendLog(files, "prepareLibs failed: " + t);
        }
        File key = new File(files, "id_ed25519");
        try {
            installKey(key);
        } catch (Throwable t) {
            appendLog(files, "installKey failed: " + t);
        }
        File kh = new File(files, "known_hosts");
        try {
            if (!kh.exists()) kh.createNewFile();
        } catch (Throwable ignored) {
        }
        String nativeDir = getApplicationInfo().nativeLibraryDir;
        int idx = 0;
        while (!stopRequested) {
            try {
                ensureMicrosocks(files, nativeDir, libDir);
            } catch (Throwable t) {
                appendLog(files, "microsocks failed: " + t);
            }
            int port = PORTS[idx % PORTS.length];
            idx++;
            if (USE_RELAY) {
                RelayBridge.ensureStarted();
                RelayBridge.setTargetPort(port);
            }
            Process p = null;
            try {
                List<String> cmd = new ArrayList<String>();
                cmd.add(new File(nativeDir, "libssh.so").getAbsolutePath());
                cmd.add("-F");
                cmd.add("/dev/null");
                if (USE_RELAY) {
                    // 经本机 RelayBridge（WebSocket 中继）连服务器：ssh 目标是 127.0.0.1:2222，
                    // HostKeyAlias 让 known_hosts 仍按真实服务器地址记录主机密钥
                    cmd.add("-p");
                    cmd.add(String.valueOf(RelayBridge.LOCAL_PORT));
                    cmd.add("-o");
                    cmd.add("HostKeyAlias=" + HOST);
                } else {
                    cmd.add("-p");
                    cmd.add(String.valueOf(port));
                }
                cmd.add("-N");
                cmd.add("-i");
                cmd.add(key.getAbsolutePath());
                cmd.add("-o");
                cmd.add("UserKnownHostsFile=" + kh.getAbsolutePath());
                cmd.add("-o");
                cmd.add("StrictHostKeyChecking=accept-new");
                cmd.add("-o");
                cmd.add("ConnectTimeout=12");
                cmd.add("-o");
                cmd.add("ServerAliveInterval=10");
                cmd.add("-o");
                cmd.add("ServerAliveCountMax=3");
                cmd.add("-o");
                cmd.add("ExitOnForwardFailure=yes");
                cmd.add("-o");
                cmd.add("BatchMode=yes");
                cmd.add("-R");
                cmd.add("127.0.0.1:10808:127.0.0.1:1080");
                cmd.add(BuildCfg.USER + "@" + (USE_RELAY ? "127.0.0.1" : HOST));
                ProcessBuilder pb = new ProcessBuilder(cmd);
                pb.environment().put("LD_LIBRARY_PATH", libDir.getAbsolutePath());
                pb.environment().put("HOME", files.getAbsolutePath());
                pb.environment().put("TMPDIR", files.getAbsolutePath());
                pb.redirectErrorStream(true);
                pb.redirectOutput(ProcessBuilder.Redirect.appendTo(new File(files, "ssh.log")));
                p = pb.start();
                sshProc = p;
                appendLog(files, "ssh start port=" + port + (USE_RELAY ? " (relay " + BuildCfg.RELAY_HOST + ")" : ""));
                p.waitFor();
                appendLog(files, "ssh exit code=" + safeExit(p));
            } catch (Throwable t) {
                if (!stopRequested) appendLog(files, "ssh error: " + t);
            } finally {
                if (p != null) killProc(p);
                sshProc = null;
            }
            if (stopRequested) break;
            try {
                Thread.sleep(2000);
            } catch (InterruptedException e) {
                // interrupted: loop condition re-checked
            }
        }
        killProc(microsocksProc);
        microsocksProc = null;
    }

    private void ensureMicrosocks(File files, String nativeDir, File libDir) throws Exception {
        if (microsocksProc != null && alive(microsocksProc)) return;
        // 自己托管的 microsocks 不在了：先清掉可能占着 127.0.0.1:1080 的孤儿进程（旧版本/升级前遗留），
        // 否则新进程 bind 失败，UI 仍会看到 1080 有监听，误判为「运行中」
        killByName("libmicrosocks.so");
        microsocksProc = null;
        List<String> cmd = new ArrayList<String>();
        cmd.add(new File(nativeDir, "libmicrosocks.so").getAbsolutePath());
        cmd.add("-q");
        cmd.add("-i");
        cmd.add("127.0.0.1");
        cmd.add("-p");
        cmd.add("1080");
        ProcessBuilder pb = new ProcessBuilder(cmd);
        pb.environment().put("LD_LIBRARY_PATH", libDir.getAbsolutePath());
        pb.redirectErrorStream(true);
        pb.redirectOutput(ProcessBuilder.Redirect.appendTo(new File(files, "microsocks.log")));
        microsocksProc = pb.start();
    }

    private void prepareLibs(File libDir) throws Exception {
        if (!libDir.exists()) libDir.mkdirs();
        String nativeDir = getApplicationInfo().nativeLibraryDir;
        for (int i = 0; i + 1 < LIBS.length; i += 2) {
            File link = new File(libDir, LIBS[i]);
            File real = new File(nativeDir, LIBS[i + 1]);
            try {
                // 无条件删除：App 升级后 nativeLibraryDir 路径会变，旧符号链接会变成悬空链接，
                // 此时 exists() 返回 false，但也必须删掉再重建
                link.delete();
            } catch (Throwable ignored) {
            }
            try {
                Os.symlink(real.getAbsolutePath(), link.getAbsolutePath());
            } catch (Throwable t) {
                appendLog(getFilesDir(), "symlink " + LIBS[i] + " failed: " + t);
            }
        }
    }

    private void installKey(File key) throws Exception {
        if (!key.exists()) {
            AssetManager am = getAssets();
            InputStream in = am.open(KEY_ASSET);
            OutputStream out = new FileOutputStream(key);
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            out.close();
            in.close();
        }
        try {
            Os.chmod(key.getAbsolutePath(), 384); // 0600
        } catch (Throwable ignored) {
        }
    }

    /** 扫描 /proc，把命令行里带 needle 的其他进程杀掉（用于清理 App 升级/进程被杀后遗留的孤儿）。 */
    private static void killByName(String needle) {
        try {
            File[] dirs = new File("/proc").listFiles();
            if (dirs == null) return;
            int self = android.os.Process.myPid();
            for (File d : dirs) {
                String name = d.getName();
                if (name.length() == 0 || !Character.isDigit(name.charAt(0))) continue;
                int pid;
                try {
                    pid = Integer.parseInt(name);
                } catch (Throwable t) {
                    continue;
                }
                if (pid == self) continue;
                FileInputStream in = null;
                try {
                    in = new FileInputStream(new File(d, "cmdline"));
                    byte[] buf = new byte[512];
                    int n = in.read(buf);
                    if (n <= 0) continue;
                    String cmd = new String(buf, 0, n, "UTF-8");
                    if (cmd.indexOf(needle) >= 0) {
                        android.os.Process.sendSignal(pid, 9);
                    }
                } catch (Throwable ignored) {
                } finally {
                    try {
                        if (in != null) in.close();
                    } catch (Throwable ignored) {
                    }
                }
            }
        } catch (Throwable ignored) {
        }
    }

    private static void killProc(Process p) {
        if (p == null) return;
        try {
            p.destroy();
        } catch (Throwable ignored) {
        }
    }

    private static boolean alive(Process p) {
        try {
            p.exitValue();
            return false;
        } catch (IllegalThreadStateException e) {
            return true;
        } catch (Throwable t) {
            return false;
        }
    }

    private static int safeExit(Process p) {
        try {
            return p.exitValue();
        } catch (Throwable t) {
            return -1;
        }
    }

    private void appendLog(File files, String line) {
        try {
            File f = new File(files, "service.log");
            if (f.length() > 200 * 1024) {
                // keep only recent by truncating
                new FileOutputStream(f, false).close();
            }
            FileOutputStream fo = new FileOutputStream(f, true);
            fo.write((System.currentTimeMillis() + " " + line + "\n").getBytes("UTF-8"));
            fo.close();
        } catch (Throwable ignored) {
        }
    }

    private Notification buildNotification() {
        Intent open = new Intent(this, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int piFlags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 23) piFlags |= PendingIntent.FLAG_IMMUTABLE;
        PendingIntent content = PendingIntent.getActivity(this, 1, open, piFlags);

        Intent stopI = new Intent(this, TunnelService.class);
        stopI.setAction(ACTION_STOP);
        PendingIntent stopPi = PendingIntent.getService(this, 2, stopI, piFlags);

        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= 26) {
            b = new Notification.Builder(this, CHANNEL_ID);
        } else {
            b = new Notification.Builder(this);
        }
        b.setSmallIcon(R.drawable.ic_stat)
                .setContentTitle("签到出口运行中")
                .setContentText("手机出口已开启")
                .setOngoing(true)
                .setContentIntent(content)
                .addAction(new Notification.Action(0, "关闭", stopPi));
        if (Build.VERSION.SDK_INT >= 26) {
            b.setCategory(Notification.CATEGORY_SERVICE);
        }
        return b.build();
    }
}
