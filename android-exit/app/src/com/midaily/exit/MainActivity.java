package com.midaily.exit;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.net.InetSocketAddress;
import java.net.Socket;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity {

    private static final int COLOR_TEXT = 0xFF111827;
    private static final int COLOR_SUB = 0xFF6B7280;
    private static final int COLOR_BG = 0xFFF3F5F7;
    private static final int COLOR_CARD = 0xFFFFFFFF;
    private static final int COLOR_GREEN = 0xFF16A34A;
    private static final int COLOR_GREY_DOT = 0xFF9CA3AF;
    private static final int COLOR_AMBER = 0xFFF59E0B;

    private TextView statusText;
    private TextView statusSub;
    private TextView startBtn;
    private TextView stopBtn;
    private View statusDot;
    private EditText hostEt;
    private EditText userEt;
    private EditText portsEt;
    private EditText relayHostEt;
    private EditText relayTokenEt;
    private EditText remotePortEt;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final ExecutorService exec = Executors.newSingleThreadExecutor();

    private boolean polling = false;
    private int busyTarget = 0; // 1 = waiting for running, 2 = waiting for stopped
    private long busyUntil = 0;

    private final Runnable pollTask = new Runnable() {
        @Override
        public void run() {
            pollOnce();
            if (polling) handler.postDelayed(this, 1000);
        }
    };

    private int dp(float v) {
        return Math.round(getResources().getDisplayMetrics().density * v);
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(COLOR_BG);
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(dp(22), dp(40), dp(22), dp(24));

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(COLOR_BG);
        scroll.setFillViewport(true);
        scroll.addView(root);

        TextView title = new TextView(this);
        title.setText("签到出口");
        title.setTextColor(COLOR_TEXT);
        title.setTextSize(27);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setGravity(Gravity.CENTER);
        root.addView(title);

        TextView sub = new TextView(this);
        sub.setText("手机出口开关");
        sub.setTextColor(COLOR_SUB);
        sub.setTextSize(13);
        sub.setGravity(Gravity.CENTER);
        sub.setPadding(0, dp(6), 0, 0);
        root.addView(sub);

        // Status card
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.HORIZONTAL);
        card.setGravity(Gravity.CENTER_VERTICAL);
        card.setPadding(dp(20), dp(22), dp(20), dp(22));
        GradientDrawable cardBg = new GradientDrawable();
        cardBg.setColor(COLOR_CARD);
        cardBg.setCornerRadius(dp(18));
        cardBg.setStroke(dp(1), 0xFFE5E7EB);
        card.setBackground(cardBg);
        LinearLayout.LayoutParams cardLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        cardLp.topMargin = dp(28);
        root.addView(card, cardLp);

        statusDot = new View(this);
        GradientDrawable dotBg = new GradientDrawable();
        dotBg.setShape(GradientDrawable.OVAL);
        dotBg.setColor(COLOR_GREY_DOT);
        statusDot.setBackground(dotBg);
        LinearLayout.LayoutParams dotLp = new LinearLayout.LayoutParams(dp(12), dp(12));
        card.addView(statusDot, dotLp);

        LinearLayout statusCol = new LinearLayout(this);
        statusCol.setOrientation(LinearLayout.VERTICAL);
        LinearLayout.LayoutParams colLp = new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        colLp.leftMargin = dp(14);
        card.addView(statusCol, colLp);

        statusText = new TextView(this);
        statusText.setText("检查中…");
        statusText.setTextColor(COLOR_SUB);
        statusText.setTextSize(18);
        statusText.setTypeface(Typeface.DEFAULT_BOLD);
        statusCol.addView(statusText);

        statusSub = new TextView(this);
        statusSub.setText("正在检测本地出口状态");
        statusSub.setTextColor(COLOR_SUB);
        statusSub.setTextSize(12);
        statusSub.setPadding(0, dp(3), 0, 0);
        statusCol.addView(statusSub);

        // Start button
        startBtn = new TextView(this);
        startBtn.setText("开启出口");
        startBtn.setTextColor(Color.WHITE);
        startBtn.setTextSize(17);
        startBtn.setTypeface(Typeface.DEFAULT_BOLD);
        startBtn.setGravity(Gravity.CENTER);
        GradientDrawable startBg = new GradientDrawable();
        startBg.setColor(COLOR_GREEN);
        startBg.setCornerRadius(dp(16));
        startBtn.setBackground(startBg);
        startBtn.setClickable(true);
        startBtn.setFocusable(true);
        LinearLayout.LayoutParams btnLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(58));
        btnLp.topMargin = dp(28);
        root.addView(startBtn, btnLp);

        // Stop button
        stopBtn = new TextView(this);
        stopBtn.setText("关闭出口");
        stopBtn.setTextColor(0xFF374151);
        stopBtn.setTextSize(17);
        stopBtn.setTypeface(Typeface.DEFAULT_BOLD);
        stopBtn.setGravity(Gravity.CENTER);
        GradientDrawable stopBg = new GradientDrawable();
        stopBg.setColor(COLOR_CARD);
        stopBg.setCornerRadius(dp(16));
        stopBg.setStroke(dp(1), 0xFFD1D5DB);
        stopBtn.setBackground(stopBg);
        stopBtn.setClickable(true);
        stopBtn.setFocusable(true);
        LinearLayout.LayoutParams btn2Lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(58));
        btn2Lp.topMargin = dp(12);
        root.addView(stopBtn, btn2Lp);

        // Footer note
        TextView note = new TextView(this);
        note.setText("开启后请保持手机联网\n可切换到其他应用或锁屏\n网络切换后会自动重连隧道");
        note.setTextColor(COLOR_SUB);
        note.setTextSize(12);
        note.setGravity(Gravity.CENTER);
        note.setLineSpacing(dp(4), 1f);
        LinearLayout.LayoutParams noteLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        noteLp.topMargin = dp(34);
        root.addView(note, noteLp);

        // ---------- 出口配置（运行时参数，保存后生效，不用重新打包 APK） ----------
        LinearLayout cfgCard = new LinearLayout(this);
        cfgCard.setOrientation(LinearLayout.VERTICAL);
        cfgCard.setPadding(dp(18), dp(18), dp(18), dp(18));
        GradientDrawable cfgBg = new GradientDrawable();
        cfgBg.setColor(COLOR_CARD);
        cfgBg.setCornerRadius(dp(18));
        cfgBg.setStroke(dp(1), 0xFFE5E7EB);
        cfgCard.setBackground(cfgBg);
        LinearLayout.LayoutParams cfgLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        cfgLp.topMargin = dp(28);
        root.addView(cfgCard, cfgLp);

        TextView cfgTitle = new TextView(this);
        cfgTitle.setText("出口配置");
        cfgTitle.setTextColor(COLOR_TEXT);
        cfgTitle.setTextSize(16);
        cfgTitle.setTypeface(Typeface.DEFAULT_BOLD);
        cfgCard.addView(cfgTitle);

        TextView cfgTip = new TextView(this);
        cfgTip.setText("保存后自动重启出口生效，不用重装 APK；留空 = 用打包默认值");
        cfgTip.setTextColor(COLOR_SUB);
        cfgTip.setTextSize(12);
        cfgTip.setPadding(0, dp(4), 0, dp(2));
        cfgCard.addView(cfgTip);

        hostEt = addField(cfgCard, "服务器", "IP 或域名", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        userEt = addField(cfgCard, "SSH 用户", "root", InputType.TYPE_CLASS_TEXT);
        portsEt = addField(cfgCard, "SSH 端口", "22,8443", InputType.TYPE_CLASS_TEXT);
        relayHostEt = addField(cfgCard, "Relay 域名", "留空 = 直连服务器", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        relayTokenEt = addField(cfgCard, "Relay 口令", "Worker 的 RELAY_TOKEN", InputType.TYPE_CLASS_TEXT);
        remotePortEt = addField(cfgCard, "转发端口", "10808", InputType.TYPE_CLASS_NUMBER);

        fillConfigFields(Cfg.load(this));

        TextView saveBtn = new TextView(this);
        saveBtn.setText("保存配置");
        saveBtn.setTextColor(Color.WHITE);
        saveBtn.setTextSize(15);
        saveBtn.setTypeface(Typeface.DEFAULT_BOLD);
        saveBtn.setGravity(Gravity.CENTER);
        GradientDrawable saveBg = new GradientDrawable();
        saveBg.setColor(0xFF2563EB);
        saveBg.setCornerRadius(dp(12));
        saveBtn.setBackground(saveBg);
        saveBtn.setClickable(true);
        saveBtn.setFocusable(true);
        LinearLayout.LayoutParams saveLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(48));
        saveLp.topMargin = dp(18);
        cfgCard.addView(saveBtn, saveLp);
        saveBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onSaveClicked();
            }
        });

        TextView resetBtn = new TextView(this);
        resetBtn.setText("清除配置，恢复打包默认");
        resetBtn.setTextColor(COLOR_SUB);
        resetBtn.setTextSize(12);
        resetBtn.setGravity(Gravity.CENTER);
        resetBtn.setPadding(0, dp(12), 0, 0);
        resetBtn.setClickable(true);
        resetBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                Cfg.reset(MainActivity.this);
                fillConfigFields(Cfg.load(MainActivity.this));
                toast("已清除配置，显示打包默认值");
            }
        });
        cfgCard.addView(resetBtn);

        startBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onStartClicked();
            }
        });
        stopBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onStopClicked();
            }
        });

        setContentView(scroll);
        applyState(false, "检查中…", "正在检测本地出口状态", COLOR_GREY_DOT);
        requestNotificationPermissionIfNeeded();
    }

    // ---------- 出口配置 ----------

    private EditText addField(LinearLayout parent, String label, String hint, int inputType) {
        TextView l = new TextView(this);
        l.setText(label);
        l.setTextColor(COLOR_SUB);
        l.setTextSize(12);
        LinearLayout.LayoutParams llp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        llp.topMargin = dp(12);
        parent.addView(l, llp);

        EditText et = new EditText(this);
        et.setHint(hint);
        et.setHintTextColor(0xFF9CA3AF);
        et.setTextColor(COLOR_TEXT);
        et.setTextSize(14);
        et.setInputType(inputType);
        et.setSingleLine(true);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xFFF9FAFB);
        bg.setCornerRadius(dp(10));
        bg.setStroke(dp(1), 0xFFD1D5DB);
        et.setBackground(bg);
        et.setPadding(dp(12), dp(10), dp(12), dp(10));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(4);
        parent.addView(et, lp);
        return et;
    }

    private void fillConfigFields(Cfg c) {
        hostEt.setText(c.host);
        userEt.setText(c.user);
        StringBuilder ps = new StringBuilder();
        for (int i = 0; i < c.ports.length; i++) {
            if (i > 0) ps.append(',');
            ps.append(c.ports[i]);
        }
        portsEt.setText(ps.toString());
        relayHostEt.setText(c.relayHost);
        relayTokenEt.setText(c.relayToken);
        remotePortEt.setText(String.valueOf(c.remotePort));
    }

    private void onSaveClicked() {
        String host = hostEt.getText().toString().trim();
        String user = userEt.getText().toString().trim();
        String portsStr = portsEt.getText().toString().trim();
        String relayHost = relayHostEt.getText().toString().trim();
        String relayToken = relayTokenEt.getText().toString().trim();
        String remoteStr = remotePortEt.getText().toString().trim();

        if (host.length() == 0) {
            toast("请填写服务器地址");
            return;
        }
        if (user.length() == 0) {
            toast("请填写 SSH 用户");
            return;
        }
        boolean badPort = portsStr.length() == 0;
        for (String p : portsStr.split("[,，\\s]+")) {
            if (p.trim().length() == 0) continue;
            try {
                int v = Integer.parseInt(p.trim());
                if (v < 1 || v > 65535) badPort = true;
            } catch (NumberFormatException e) {
                badPort = true;
            }
        }
        if (badPort) {
            toast("SSH 端口格式不对，如 22,8443");
            return;
        }
        if ((relayHost.length() == 0) != (relayToken.length() == 0)) {
            toast("Relay 域名和口令要么都填，要么都空（直连）");
            return;
        }
        int remotePort;
        try {
            remotePort = Integer.parseInt(remoteStr);
        } catch (NumberFormatException e) {
            remotePort = 0;
        }
        if (remotePort < 1 || remotePort > 65535) {
            toast("转发端口需为 1-65535");
            return;
        }

        Cfg.save(this, host, user, portsStr, relayHost, relayToken, remotePort);

        if (TunnelService.isActive()) {
            // 配置改了：停掉旧隧道再开一条，新参数立即生效
            try {
                stopService(new Intent(this, TunnelService.class));
            } catch (Throwable ignored) {
            }
            final Intent si = new Intent(this, TunnelService.class);
            handler.postDelayed(new Runnable() {
                @Override
                public void run() {
                    try {
                        if (Build.VERSION.SDK_INT >= 26) startForegroundService(si);
                        else startService(si);
                    } catch (Throwable t) {
                        toast("重启失败：" + t.getMessage());
                    }
                }
            }, 700);
            busyTarget = 1;
            busyUntil = System.currentTimeMillis() + 15000;
            applyState(false, "正在开启…", "配置已保存，正在重启出口", COLOR_AMBER);
            toast("配置已保存，正在重启出口");
        } else {
            toast("配置已保存，点「开启出口」生效");
        }
    }

    private void requestNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT >= 33) {
            try {
                if (checkSelfPermission("android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 101);
                }
            } catch (Throwable ignored) {
            }
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        polling = true;
        handler.post(pollTask);
    }

    @Override
    protected void onPause() {
        super.onPause();
        polling = false;
        handler.removeCallbacks(pollTask);
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        polling = false;
        handler.removeCallbacks(pollTask);
        exec.shutdownNow();
    }

    // ---------- actions ----------

    private void onStartClicked() {
        Intent si = new Intent(this, TunnelService.class);
        try {
            if (Build.VERSION.SDK_INT >= 26) startForegroundService(si);
            else startService(si);
        } catch (Throwable t) {
            toast("启动失败：" + t.getMessage());
            return;
        }
        busyTarget = 1;
        busyUntil = System.currentTimeMillis() + 15000;
        applyState(false, "正在开启…", "正在启动本地出口", COLOR_AMBER);
    }

    private void onStopClicked() {
        try {
            stopService(new Intent(this, TunnelService.class));
        } catch (Throwable ignored) {
        }
        busyTarget = 2;
        busyUntil = System.currentTimeMillis() + 8000;
        applyState(true, "正在关闭…", "正在停止本地出口", COLOR_AMBER);
    }

    // ---------- state polling ----------

    private void pollOnce() {
        exec.execute(new Runnable() {
            @Override
            public void run() {
                // 必须同时满足：服务在跑 + 本地 1080 有监听。
                // 只看端口会把 App 升级/被杀后遗留的孤儿 microsocks 当成「运行中」。
                final boolean up = TunnelService.isActive() && isPortOpen();
                handler.post(new Runnable() {
                    @Override
                    public void run() {
                        handleState(up);
                    }
                });
            }
        });
    }

    private boolean isPortOpen() {
        Socket s = new Socket();
        try {
            s.connect(new InetSocketAddress("127.0.0.1", 1080), 250);
            return true;
        } catch (Throwable t) {
            return false;
        } finally {
            try {
                s.close();
            } catch (Throwable ignored) {
            }
        }
    }

    private void handleState(boolean up) {
        if (!polling) return;
        long now = System.currentTimeMillis();
        if (busyTarget == 1) {
            if (up) {
                busyTarget = 0;
                applyState(true, "运行中", "出口已开启，隧道会自动保持连接", COLOR_GREEN);
            } else if (now > busyUntil) {
                busyTarget = 0;
                applyState(false, "未开启", "开启超时，请再试一次", COLOR_GREY_DOT);
                toast("开启超时，请再试一次");
            }
        } else if (busyTarget == 2) {
            if (!up) {
                busyTarget = 0;
                applyState(false, "未开启", "点击下方按钮开启手机出口", COLOR_GREY_DOT);
            } else if (now > busyUntil) {
                busyTarget = 0;
                applyState(true, "运行中", "出口已开启，隧道会自动保持连接", COLOR_GREEN);
            }
        } else {
            if (up) {
                applyState(true, "运行中", "出口已开启，隧道会自动保持连接", COLOR_GREEN);
            } else {
                applyState(false, "未开启", "点击下方按钮开启手机出口", COLOR_GREY_DOT);
            }
        }
    }

    private void applyState(boolean running, String text, String sub, int dotColor) {
        statusText.setText(text);
        statusSub.setText(sub);
        statusText.setTextColor(running ? COLOR_TEXT : COLOR_SUB);
        GradientDrawable dot = (GradientDrawable) statusDot.getBackground();
        dot.setColor(dotColor);
        startBtn.setAlpha(running ? 0.45f : 1f);
        stopBtn.setAlpha(running ? 1f : 0.6f);
    }

    private void toast(String msg) {
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show();
    }
}
