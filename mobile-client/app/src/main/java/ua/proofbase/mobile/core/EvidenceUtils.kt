package ua.proofbase.mobile.core

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.webkit.MimeTypeMap
import androidx.core.content.FileProvider
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest
import java.time.Instant
import java.util.UUID

object EvidenceUtils {
    private fun evidencesDir(context: Context): File =
        File(context.filesDir, "evidences").apply { mkdirs() }

    fun createEvidenceFile(context: Context, extension: String = "jpg"): File =
        File(evidencesDir(context), "stand_${System.currentTimeMillis()}_${UUID.randomUUID().toString().take(6)}.$extension")

    fun fileToUri(context: Context, file: File): Uri =
        FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file)

    fun copyUriToEvidenceFile(context: Context, uri: Uri): Pair<File, String> {
        val resolver = context.contentResolver
        val mimeType = resolver.getType(uri) ?: "image/jpeg"
        val ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(mimeType) ?: "jpg"
        val destFile = createEvidenceFile(context, ext)

        val input = resolver.openInputStream(uri)
            ?: error("Не вдалося прочитати вибраний файл.")
        input.use { stream ->
            FileOutputStream(destFile).use { out ->
                stream.copyTo(out)
            }
        }
        return destFile to mimeType
    }

    fun sha256Hex(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().buffered().use { input ->
            val buffer = ByteArray(8192)
            while (true) {
                val read = input.read(buffer)
                if (read <= 0) break
                digest.update(buffer, 0, read)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }

    fun loadThumbnail(file: File, maxSizePx: Int = 512): Bitmap? {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(file.absolutePath, bounds)
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null

        var sample = 1
        while (bounds.outWidth / sample > maxSizePx || bounds.outHeight / sample > maxSizePx) {
            sample *= 2
        }
        val opts = BitmapFactory.Options().apply { inSampleSize = sample }
        return BitmapFactory.decodeFile(file.absolutePath, opts)
    }

    fun utcNowIso(): String = Instant.now().toString()

    fun newClientUuid(): String = UUID.randomUUID().toString()
}
