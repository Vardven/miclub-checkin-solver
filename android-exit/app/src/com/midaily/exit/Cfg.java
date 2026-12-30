package com.midaily.exit;

import android.content.Context;
import android.content.SharedPreferences;

/**
 * 运行时配置：App 内「出口配置」保存到 SharedPreferences；没配置过的项回退到打包时注入的
 * BuildCfg 默认值（build_app.sh 的 EXIT_* 环境变量）。改完点「保存」并重新开启出口即生效，
 * 不需要重新打包 APK。
 */
final class Cfg {

    private static final String PREFS = "exit_cfg";
    private static final String K_HOST = "host";
    private static final String K_USER = "user";
    private static final String K_PORTS = "ports";
    private static final String K_RELAY_HOST = "relay_host";
    private static final String K_RELAY_TOKEN = "relay_token";
    private static final String K_REMOTE_PORT = "remote_port";

    static final String DEF_PORTS = "22,8443";
    static final int DEF_REMOTE_PORT = 10808;

    final String host;
    final String user;
    final int[] ports;
    final String relayHost;
    final String relayToken;
    final int remotePort;

    private Cfg(String host, String user, int[] ports, String relayHost, String relayToken, int remotePort) {
        this.host = host;
        this.user = user;
        this.ports = ports;
        this.relayHost = relayHost;
        this.relayToken = relayToken;
        this.remotePort = remotePort;
    }

    /** 只有 Relay 域名和口令都填了才走中继，否则直连服务器。 */
    boolean useRelay() {
        return relayHost != null && relayHost.length() > 0 && relayToken != null && relayToken.length() > 0;
    }

    static Cfg load(Context ctx) {
        SharedPreferences sp = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String host = sp.contains(K_HOST) ? sp.getString(K_HOST, "").trim() : BuildCfg.HOST;
        String user = sp.contains(K_USER) ? sp.getString(K_USER, "").trim() : BuildCfg.USER;
        String portsStr = sp.contains(K_PORTS) ? sp.getString(K_PORTS, "").trim() : DEF_PORTS;
        String relayHost = sp.contains(K_RELAY_HOST) ? sp.getString(K_RELAY_HOST, "").trim() : BuildCfg.RELAY_HOST;
        String relayToken = sp.contains(K_RELAY_TOKEN) ? sp.getString(K_RELAY_TOKEN, "").trim() : BuildCfg.RELAY_TOKEN;
        int remotePort = sp.getInt(K_REMOTE_PORT, DEF_REMOTE_PORT);
        if (host == null) host = "";
        if (user == null || user.length() == 0) user = "root";
        if (relayHost == null) relayHost = "";
        if (relayToken == null) relayToken = "";
        if (remotePort < 1 || remotePort > 65535) remotePort = DEF_REMOTE_PORT;
        return new Cfg(host, user, parsePorts(portsStr), relayHost, relayToken, remotePort);
    }

    static void save(Context ctx, String host, String user, String portsStr, String relayHost, String relayToken, int remotePort) {
        SharedPreferences.Editor ed = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit();
        ed.putString(K_HOST, safe(host));
        ed.putString(K_USER, safe(user));
        ed.putString(K_PORTS, safe(portsStr));
        ed.putString(K_RELAY_HOST, safe(relayHost));
        ed.putString(K_RELAY_TOKEN, safe(relayToken));
        ed.putInt(K_REMOTE_PORT, remotePort);
        ed.apply();
    }

    static void reset(Context ctx) {
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().clear().apply();
    }

    private static String safe(String s) {
        return s == null ? "" : s.trim();
    }

    /** "22,8443" → [22, 8443]；解析不了返回默认端口。 */
    static int[] parsePorts(String s) {
        if (s != null) {
            String[] parts = s.split("[,，\\s]+");
            int[] out = new int[parts.length];
            int n = 0;
            for (String p : parts) {
                p = p.trim();
                if (p.length() == 0) continue;
                try {
                    int v = Integer.parseInt(p);
                    if (v >= 1 && v <= 65535) out[n++] = v;
                } catch (NumberFormatException ignored) {
                }
            }
            if (n > 0) {
                int[] trimmed = new int[n];
                System.arraycopy(out, 0, trimmed, 0, n);
                return trimmed;
            }
        }
        return new int[]{22, 8443};
    }
}
