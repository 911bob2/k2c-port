// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.util.Log

/**
 * Keeps the app's process in the foreground while a Steam sign-in waits for the player: the
 * approval in the Steam app, or a code from the Steam app or the e-mail. Without it, a phone
 * short of memory (or a maker's battery manager) closes the patcher as soon as the player
 * switches to the Steam app, and Steam's request, which lives in this process, is gone.
 *
 * It does no work of its own; the sign-in runs in the screens' model. It ends with the sign-in,
 * and after [LIMIT_MS] at the latest.
 */
class SignInService : Service() {
    private val main = Handler(Looper.getMainLooper())
    private val timeout = Runnable { stop() }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stop()
            return START_NOT_STICKY
        }
        val manager = getSystemService(NOTIFICATION_SERVICE) as NotificationManager
        manager.createNotificationChannel(NotificationChannel(CHANNEL, "Steam sign-in", NotificationManager.IMPORTANCE_LOW))
        val phase = intent?.getStringExtra(EXTRA_PHASE) ?: SteamLogin.Phase.WORKING.name
        val text = when (phase) {
            SteamLogin.Phase.APPROVE.name -> "Approve it in the Steam app, then come back here."
            SteamLogin.Phase.CODE.name -> "Come back here and type the Steam Guard code."
            else -> "Contacting Steam…"
        }
        val open = PendingIntent.getActivity(this, 2,
            Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP).putExtra(PatchService.EXTRA_SHOW, "signin"),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val notification = Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_lock_idle_lock)
            .setContentTitle("Steam sign-in is open")
            .setContentText(text)
            .setOngoing(true).setOnlyAlertOnce(true)
            .setContentIntent(open)
            .build()
        try {
            if (Build.VERSION.SDK_INT >= 34) {
                startForeground(NOTIFICATION, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
            } else {
                startForeground(NOTIFICATION, notification)
            }
        } catch (refused: RuntimeException) {
            // Android refused the foreground (the app was not in front): the sign-in goes on
            // without this protection.
            Log.w(PatchService.TAG, "sign-in without a foreground notification: $refused")
        }
        main.removeCallbacks(timeout)
        main.postDelayed(timeout, LIMIT_MS)
        return START_NOT_STICKY
    }

    private fun stop() {
        main.removeCallbacks(timeout)
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        main.removeCallbacks(timeout)
        super.onDestroy()
    }

    /** The model's side: start, update and end the service, and the marker that outlives the process. */
    class Holder(private val context: Context) : SteamLogin.Hold {
        private val prefs = context.getSharedPreferences("steam_login", Context.MODE_PRIVATE)
        private var running = false

        override fun start(phase: SteamLogin.Phase) {
            try {
                context.startForegroundService(Intent(context, SignInService::class.java).putExtra(EXTRA_PHASE, phase.name))
                running = true
            } catch (refused: RuntimeException) {
                // In the background Android may refuse; the sign-in goes on without it.
                Log.w(PatchService.TAG, "the sign-in's notification could not start: $refused")
            }
        }

        override fun stop() {
            if (!running) return
            running = false
            try {
                context.startService(Intent(context, SignInService::class.java).setAction(ACTION_STOP))
            } catch (refused: RuntimeException) {
                // The service is not running, or the app is in the background: it ends by its time limit.
            }
        }

        override var openSince: Long
            get() = prefs.getLong("open_since", 0)
            set(value) {
                prefs.edit().putLong("open_since", value).commit()
            }
    }

    companion object {
        const val CHANNEL = "signin"
        const val EXTRA_PHASE = "phase"
        const val ACTION_STOP = "org.k2c.patcher.action.SIGNIN_STOP"
        private const val NOTIFICATION = 5
        /** Steam's sign-in requests end long before this. */
        const val LIMIT_MS = 20L * 60 * 1000
    }
}
