package io.github.slavanosik.messylyricsembedder

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import android.provider.Settings
import android.view.View
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import io.github.slavanosik.messylyricsembedder.databinding.ActivityMainBinding
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File

class MainActivity : AppCompatActivity() {

    private lateinit var binding: ActivityMainBinding
    private var activeJob: Job? = null

    private val progressFile: File
        get() = File(filesDir, "lyrics_progress.json")

    private val pickTracksLauncher =
        registerForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
            if (uris.isNotEmpty()) {
                runSingleTracks(uris)
            }
        }

    private val pickFolderLauncher =
        registerForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
            if (uri != null) {
                val resolved = resolveTreeUriToPath(uri)
                if (resolved != null) {
                    binding.etFolderPath.setText(resolved)
                } else {
                    appendLog("Could not resolve folder URI to POSIX path: $uri")
                }
            }
        }

    private val legacyPermLauncher =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
            updatePermissionBanner()
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(this))
        }

        val defaultMusic = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_MUSIC).absolutePath
        binding.etFolderPath.setText(defaultMusic)
        updateStats(0, 0, 0)

        binding.btnPickTracks.setOnClickListener {
            pickTracksLauncher.launch(arrayOf("audio/*"))
        }

        binding.btnGrantPerm.setOnClickListener {
            requestStoragePermission()
        }

        binding.chipMusic.setOnClickListener {
            binding.etFolderPath.setText(
                Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_MUSIC).absolutePath
            )
        }

        binding.chipDownload.setOnClickListener {
            binding.etFolderPath.setText(
                Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS).absolutePath
            )
        }

        binding.chipPickFolder.setOnClickListener {
            pickFolderLauncher.launch(null)
        }

        binding.btnScanFolder.setOnClickListener {
            startFolderScan()
        }

        binding.btnStop.setOnClickListener {
            activeJob?.cancel()
        }

        binding.btnClearCache.setOnClickListener {
            lifecycleScope.launch(Dispatchers.IO) {
                val py = Python.getInstance()
                val bridge = py.getModule("android_bridge")
                bridge.callAttr("clear_progress", progressFile.absolutePath)
                withContext(Dispatchers.Main) {
                    Toast.makeText(this@MainActivity, R.string.cache_cleared, Toast.LENGTH_SHORT).show()
                    appendLog(getString(R.string.cache_cleared))
                }
            }
        }

        updatePermissionBanner()
    }

    override fun onResume() {
        super.onResume()
        updatePermissionBanner()
    }

    private fun hasAllFilesAccess(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            Environment.isExternalStorageManager()
        } else {
            val readOk = ContextCompat.checkSelfPermission(
                this, Manifest.permission.READ_EXTERNAL_STORAGE
            ) == PackageManager.PERMISSION_GRANTED
            val writeOk = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q ||
                ContextCompat.checkSelfPermission(
                    this, Manifest.permission.WRITE_EXTERNAL_STORAGE
                ) == PackageManager.PERMISSION_GRANTED
            readOk && writeOk
        }
    }

    private fun requestStoragePermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val intent = Intent(
                Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                Uri.parse("package:$packageName")
            )
            startActivity(intent)
        } else {
            val perms = mutableListOf(Manifest.permission.READ_EXTERNAL_STORAGE)
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) {
                perms.add(Manifest.permission.WRITE_EXTERNAL_STORAGE)
            }
            legacyPermLauncher.launch(perms.toTypedArray())
        }
    }

    private fun updatePermissionBanner() {
        binding.permBanner.visibility = if (hasAllFilesAccess()) View.GONE else View.VISIBLE
    }

    private fun setRunningState(running: Boolean) {
        binding.btnPickTracks.isEnabled = !running
        binding.btnScanFolder.isEnabled = !running
        binding.btnClearCache.isEnabled = !running
        binding.btnStop.isEnabled = running
    }

    private fun runSingleTracks(uris: List<Uri>) {
        if (activeJob?.isActive == true) return
        val preferSynced = binding.swSynced.isChecked
        val overwrite = binding.swOverwrite.isChecked
        val dryRun = binding.swDryRun.isChecked

        activeJob = lifecycleScope.launch {
            setRunningState(true)
            binding.tvLog.text = ""
            binding.progressBar.isIndeterminate = false
            binding.progressBar.max = uris.size
            binding.progressBar.progress = 0
            updateStats(0, 0, 0)

            var embedded = 0
            var skipped = 0
            var notFound = 0
            val startMs = System.currentTimeMillis()
            val workDir = File(cacheDir, "work").apply { mkdirs() }

            try {
                withContext(Dispatchers.IO) {
                    val py = Python.getInstance()
                    val bridge = py.getModule("android_bridge")

                    uris.forEachIndexed { idx, uri ->
                        if (!isActive) throw CancellationException()

                        val displayName = getDisplayName(uri) ?: "track_${idx}.mp3"
                        val safeName = displayName.replace(Regex("[\\\\/:*?\"<>|]"), "_")
                        val tempFile = File(workDir, safeName)

                        withContext(Dispatchers.Main) {
                            binding.tvStatus.text = getString(R.string.status_processing, idx + 1, uris.size)
                        }

                        try {
                            contentResolver.openInputStream(uri)?.use { input ->
                                tempFile.outputStream().use { output -> input.copyTo(output) }
                            } ?: throw IllegalStateException("Cannot open input stream")

                            val jsonStr = bridge.callAttr(
                                "process_single_path",
                                tempFile.absolutePath,
                                displayName,
                                preferSynced,
                                overwrite,
                                dryRun
                            ).toString()
                            val obj = JSONObject(jsonStr)
                            val status = obj.optString("status")

                            if ((status == "embedded" || status == "embedded_synced") && !dryRun) {
                                val outStream = try {
                                    contentResolver.openOutputStream(uri, "wt")
                                } catch (_: Exception) {
                                    contentResolver.openOutputStream(uri, "w")
                                }
                                if (outStream != null) {
                                    outStream.use { out ->
                                        tempFile.inputStream().use { inp -> inp.copyTo(out) }
                                    }
                                    embedded++
                                } else {
                                    appendLog("ERR $displayName: cannot open output stream")
                                }
                            } else if (status == "found") {
                                embedded++
                            } else if (status == "skipped") {
                                skipped++
                            } else {
                                notFound++
                            }

                            withContext(Dispatchers.Main) {
                                logResultLine(obj)
                                binding.progressBar.progress = idx + 1
                                updateStats(embedded, skipped, notFound)
                            }
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            notFound++
                            withContext(Dispatchers.Main) {
                                appendLog("ERR $displayName: ${e.message}")
                                binding.progressBar.progress = idx + 1
                                updateStats(embedded, skipped, notFound)
                            }
                        } finally {
                            tempFile.delete()
                        }
                    }
                }
                val sec = (System.currentTimeMillis() - startMs) / 1000.0
                binding.tvStatus.text = getString(R.string.status_done, sec)
            } catch (_: CancellationException) {
                binding.tvStatus.text = getString(R.string.status_stopped)
            } finally {
                setRunningState(false)
            }
        }
    }

    private fun startFolderScan() {
        if (activeJob?.isActive == true) return
        if (!hasAllFilesAccess()) {
            Toast.makeText(this, R.string.err_no_permission, Toast.LENGTH_SHORT).show()
            requestStoragePermission()
            return
        }

        val folderPath = binding.etFolderPath.text?.toString()?.trim().orEmpty()
        if (folderPath.isEmpty() || !File(folderPath).isDirectory) {
            Toast.makeText(this, getString(R.string.err_invalid_folder, folderPath), Toast.LENGTH_SHORT).show()
            return
        }

        val preferSynced = binding.swSynced.isChecked
        val recursive = binding.swRecursive.isChecked
        val includeM4a = binding.swIncludeM4a.isChecked
        val overwrite = binding.swOverwrite.isChecked
        val dryRun = binding.swDryRun.isChecked

        activeJob = lifecycleScope.launch {
            setRunningState(true)
            binding.tvLog.text = ""
            binding.tvStatus.text = getString(R.string.status_scanning)
            binding.progressBar.isIndeterminate = true
            updateStats(0, 0, 0)

            var embedded = 0
            var skipped = 0
            var notFound = 0
            val startMs = System.currentTimeMillis()
            val scannedPaths = mutableListOf<String>()

            try {
                withContext(Dispatchers.IO) {
                    val py = Python.getInstance()
                    val bridge = py.getModule("android_bridge")

                    val discJson = bridge.callAttr(
                        "discover_and_filter",
                        folderPath,
                        recursive,
                        progressFile.absolutePath,
                        includeM4a
                    ).toString()
                    val disc = JSONObject(discJson)
                    val totalFiles = disc.optInt("total_files", 0)
                    val cachedCount = disc.optInt("cached_count", 0)
                    val pendingArr = disc.getJSONArray("pending")
                    val pendingCount = pendingArr.length()

                    withContext(Dispatchers.Main) {
                        appendLog("Found: $totalFiles audio files (cached: $cachedCount, to process: $pendingCount)")
                        binding.progressBar.isIndeterminate = false
                        binding.progressBar.max = pendingCount.coerceAtLeast(1)
                        binding.progressBar.progress = 0
                    }

                    for (i in 0 until pendingCount) {
                        if (!isActive) throw CancellationException()
                        val relPath = pendingArr.getString(i)

                        withContext(Dispatchers.Main) {
                            binding.tvStatus.text = getString(R.string.status_processing, i + 1, pendingCount)
                        }

                        val resJson = bridge.callAttr(
                            "process_one_file",
                            folderPath,
                            relPath,
                            preferSynced,
                            overwrite,
                            dryRun,
                            25.0,
                            includeM4a
                        ).toString()
                        val obj = JSONObject(resJson)
                        val status = obj.optString("status")

                        when (status) {
                            "embedded", "embedded_synced", "found" -> {
                                embedded++
                                if (!dryRun) {
                                    obj.optString("full_path").takeIf { it.isNotEmpty() }?.let {
                                        scannedPaths.add(it)
                                    }
                                }
                            }
                            "skipped" -> skipped++
                            else -> notFound++
                        }

                        if (!dryRun && (i + 1) % 25 == 0) {
                            bridge.callAttr("save_progress", progressFile.absolutePath)
                        }

                        withContext(Dispatchers.Main) {
                            logResultLine(obj)
                            binding.progressBar.progress = i + 1
                            updateStats(embedded, skipped, notFound)
                        }
                    }

                    if (!dryRun) {
                        bridge.callAttr("save_progress", progressFile.absolutePath)
                    }
                }

                if (scannedPaths.isNotEmpty()) {
                    MediaScannerConnection.scanFile(
                        applicationContext,
                        scannedPaths.toTypedArray(),
                        null,
                        null
                    )
                }

                val sec = (System.currentTimeMillis() - startMs) / 1000.0
                binding.tvStatus.text = getString(R.string.status_done, sec)
            } catch (_: CancellationException) {
                withContext(Dispatchers.IO) {
                    if (!dryRun) {
                        Python.getInstance().getModule("android_bridge")
                            .callAttr("save_progress", progressFile.absolutePath)
                    }
                }
                binding.tvStatus.text = getString(R.string.status_stopped)
            } catch (e: Exception) {
                appendLog("ERROR: ${e.message}")
                binding.tvStatus.text = "Error: ${e.message}"
            } finally {
                setRunningState(false)
            }
        }
    }

    private fun logResultLine(obj: JSONObject) {
        val fn = obj.optString("filename")
        val st = obj.optString("status")
        val line = when (st) {
            "embedded_synced" -> "[LRC] $fn -> ${obj.optString("matched_artist")} - ${obj.optString("matched_title")}"
            "embedded", "found" -> "[OK] $fn -> ${obj.optString("matched_artist")} - ${obj.optString("matched_title")}"
            "skipped" -> "[SKIP] $fn (${obj.optString("reason")})"
            else -> "[MISS] $fn (${obj.optString("reason").ifEmpty { obj.optString("error") }})"
        }
        appendLog(line)
    }

    private fun appendLog(line: String) {
        val current = binding.tvLog.text?.toString().orEmpty()
        binding.tvLog.text = if (current.isEmpty()) line else "$current\n$line"
        binding.logScroll.post { binding.logScroll.fullScroll(View.FOCUS_DOWN) }
    }

    private fun updateStats(embedded: Int, skipped: Int, notFound: Int) {
        binding.tvStats.text = getString(R.string.stats_template, embedded, skipped, notFound)
    }

    private fun getDisplayName(uri: Uri): String? {
        contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
            if (cursor.moveToFirst()) {
                val idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (idx >= 0) return cursor.getString(idx)
            }
        }
        return uri.lastPathSegment?.substringAfterLast('/')
    }

    private fun resolveTreeUriToPath(uri: Uri): String? {
        val docId = DocumentsContract.getTreeDocumentId(uri)
        val parts = docId.split(":", limit = 2)
        if (parts.isEmpty()) return null
        val volume = parts[0]
        val rel = parts.getOrElse(1) { "" }
        return if (volume.equals("primary", ignoreCase = true)) {
            val root = Environment.getExternalStorageDirectory().absolutePath
            if (rel.isEmpty()) root else "$root/$rel"
        } else {
            if (rel.isEmpty()) "/storage/$volume" else "/storage/$volume/$rel"
        }
    }
}
