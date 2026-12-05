package io.github.p3maker.ff7fsvr;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.os.Process;

/**
 * Restarts the app's main process. Android lets an app that may install packages reach another
 * app's OBB folder only from a process started after that permission was granted, so
 * MainActivity comes here once after the user grants it. Runs in its own process (":restart").
 */
public final class RestartActivity extends Activity {
    static final String EXTRA_PID = "pid";

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        int pid = getIntent().getIntExtra(EXTRA_PID, -1);
        if (pid > 0) Process.killProcess(pid);
        startActivity(new Intent(this, MainActivity.class)
                .putExtra(MainActivity.EXTRA_RESTARTED, true)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK));
        finish();
        Process.killProcess(Process.myPid());
    }
}
