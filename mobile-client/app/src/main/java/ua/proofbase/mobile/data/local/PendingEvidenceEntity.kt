package ua.proofbase.mobile.data.local

import androidx.room.Entity
import androidx.room.PrimaryKey

@Entity(tableName = "pending_evidences")
data class PendingEvidenceEntity(
    @PrimaryKey val clientUuid: String,
    val productId: Int,
    val protocolId: Int,
    val requirementId: Int,
    val requirementCode: String,
    val uploadedById: Int,
    val filePath: String,
    val fileName: String,
    val mimeType: String,
    val fileSize: Long,
    val sha256: String,
    val capturedAtUtc: String,
    val status: String = "pending", // "pending" | "uploading" | "failed"
    val attempts: Int = 0,
    val lastError: String? = null,
    val createdAtMs: Long = System.currentTimeMillis()
)
