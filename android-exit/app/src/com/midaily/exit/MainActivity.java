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
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.LinearLayout;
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

        setContentView(root);
        applyState(false, "检查中…", "正在检测本地出口状态", COLOR_GREY_DOT);
        requestNotificationPermissionIfNeeded();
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
