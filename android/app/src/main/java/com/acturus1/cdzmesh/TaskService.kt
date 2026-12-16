package com.acturus1.cdzmesh

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

class TaskService : Service() {
    companion object {
        const val CHANNEL_ID = "cdz_tasks"
        const val NOTIFICATION_ID = 1001
        private const val WAKE_LOCK_TAG = "CdzMesh:Tasks"
        private const val WAKE_LOCK_TIMEOUT_MS = 6 * 60 * 60 * 1000L

        fun start(context: Context) {
            val intent = Intent(context, TaskService::class.java)
            ContextCompat.startForegroundService(context, intent)
        }
    }

    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private lateinit var repository: CdzRepository
    private lateinit var notificationManager: NotificationManager
    private var wakeLock: PowerManager.WakeLock? = null
    private var foregroundShown = false

    override fun onCreate() {
        super.onCreate()
        repository = CdzRepository.get(this)
        notificationManager =
            getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        createChannel()
        val powerManager = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = powerManager.newWakeLock(
            PowerManager.PARTIAL_WAKE_LOCK,
            WAKE_LOCK_TAG,
        ).apply {
            setReferenceCounted(false)
        }

        serviceScope.launch {
            repository.jobs.collect { jobs -> onJobsChanged(jobs) }
        }
        serviceScope.launch {
            while (isActive) {
                delay(1000)
                val jobs = repository.jobs.value
                if (jobs.any { it.isActive }) {
                    updateNotification(jobs)
                }
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val jobs = repository.jobs.value
        ensureForeground(jobs)
        updateNotification(jobs)
        updateWakeLock(jobs)
        if (jobs.none { it.isActive }) {
            if (foregroundShown) {
                stopForeground(STOP_FOREGROUND_REMOVE)
                foregroundShown = false
            }
            stopSelf()
        }
        return START_NOT_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        if (foregroundShown) {
            try {
                stopForeground(STOP_FOREGROUND_REMOVE)
            } catch (_: Exception) {
                // ignore
            }
            foregroundShown = false
        }
        wakeLock?.let { lock ->
            if (lock.isHeld) {
                try {
                    lock.release()
                } catch (_: Exception) {
                    // ignore
                }
            }
        }
        wakeLock = null
        serviceScope.cancel()
        super.onDestroy()
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                getString(R.string.channel_tasks_name),
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = getString(R.string.channel_tasks_description)
                setShowBadge(false)
            }
            notificationManager.createNotificationChannel(channel)
        }
    }

    private fun onJobsChanged(jobs: List<Job>) {
        val active = jobs.any { it.isActive }
        if (active) {
            ensureForeground(jobs)
            updateNotification(jobs)
            updateWakeLock(jobs)
        } else {
            updateWakeLock(jobs)
            if (foregroundShown) {
                stopForeground(STOP_FOREGROUND_REMOVE)
                foregroundShown = false
                stopSelf()
            }
        }
    }

    private fun ensureForeground(jobs: List<Job>) {
        val notification = buildNotification(jobs)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC,
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
        foregroundShown = true
    }

    private fun updateNotification(jobs: List<Job>) {
        if (!foregroundShown) return
        notificationManager.notify(NOTIFICATION_ID, buildNotification(jobs))
    }

    private fun updateWakeLock(jobs: List<Job>) {
        val lock = wakeLock ?: return
        val active = jobs.any { it.isActive }
        try {
            if (active) {
                if (!lock.isHeld) lock.acquire(WAKE_LOCK_TIMEOUT_MS)
            } else if (lock.isHeld) {
                lock.release()
            }
        } catch (_: Exception) {
            // Разрешение WAKE_LOCK объявлено в манифесте; сбой не должен ронять сервис.
        }
    }

    private fun buildNotification(jobs: List<Job>): Notification {
        val activeJobs = jobs.filter { it.isActive }
        val running = activeJobs.count { it.status == JobStatus.RUNNING }
        val queued = activeJobs.count { it.status == JobStatus.QUEUED }
        val title = when {
            activeJobs.isEmpty() -> "ЦДЗ МЭШ"
            running > 0 -> buildString {
                append("ЦДЗ МЭШ — выполняется $running")
                if (queued > 0) append(", в очереди $queued")
            }

            else -> "ЦДЗ МЭШ — в очереди $queued"
        }
        val now = System.currentTimeMillis()
        val lines = jobs
            .sortedWith(compareByDescending<Job> { it.isActive }.thenBy { it.id })
            .map { job ->
                val icon = when (job.status) {
                    JobStatus.RUNNING -> "▶"
                    JobStatus.QUEUED -> "⏳"
                    JobStatus.DONE -> "✓"
                    JobStatus.ERROR -> "✗"
                }
                val elapsed = job.startedAtMs?.let { start ->
                    " [" + formatElapsed((job.finishedAtMs ?: now) - start) + "]"
                } ?: ""
                "$icon ${job.headerTitle}: ${job.stage}$elapsed"
            }
        val firstActive =
            activeJobs.firstOrNull { it.status == JobStatus.RUNNING } ?: activeJobs.firstOrNull()
        val contentText = if (firstActive != null) {
            "${firstActive.headerTitle} — ${firstActive.stage}"
        } else {
            "Нет активных задач"
        }
        val bigText = if (lines.isEmpty()) contentText else lines.joinToString("\n")

        val intent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(MainActivity.EXTRA_OPEN_TASKS, true)
        }
        val pendingFlags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        val contentIntent = PendingIntent.getActivity(this, 0, intent, pendingFlags)

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_cdz)
            .setContentTitle(title)
            .setContentText(contentText)
            .setStyle(NotificationCompat.BigTextStyle().bigText(bigText))
            .setContentIntent(contentIntent)
            .setOngoing(activeJobs.isNotEmpty())
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setCategory(NotificationCompat.CATEGORY_PROGRESS)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .build()
    }
}
