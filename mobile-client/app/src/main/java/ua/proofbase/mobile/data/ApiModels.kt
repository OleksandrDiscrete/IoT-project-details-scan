package ua.proofbase.mobile.data

import com.google.gson.annotations.SerializedName

data class TokenResponse(
    @SerializedName("access_token") val accessToken: String,
    @SerializedName("token_type") val tokenType: String
)

data class UserResponse(
    val id: Int,
    val email: String,
    @SerializedName("full_name") val fullName: String,
    val role: String,
    @SerializedName("is_active") val isActive: Boolean
)

data class ProductResponse(
    val id: Int,
    @SerializedName("serial_number") val serialNumber: String,
    val name: String,
    @SerializedName("qr_code") val qrCode: String,
    val description: String?
)

data class ProtocolResponse(
    val id: Int,
    @SerializedName("product_id") val productId: Int,
    @SerializedName("checklist_id") val checklistId: Int,
    val title: String,
    val status: String,
    @SerializedName("min_temp_c") val minTempC: Double?,
    @SerializedName("max_temp_c") val maxTempC: Double?,
    @SerializedName("min_current_a") val minCurrentA: Double?,
    @SerializedName("max_current_a") val maxCurrentA: Double?
)

data class MeasurementResponse(
    val id: Int,
    @SerializedName("protocol_id") val protocolId: Int,
    @SerializedName("device_id") val deviceId: String,
    @SerializedName("temperature_c") val temperatureC: Double,
    @SerializedName("current_a") val currentA: Double,
    @SerializedName("is_within_limits") val isWithinLimits: Boolean,
    @SerializedName("is_signed") val isSigned: Boolean,
    @SerializedName("measured_at") val measuredAt: String
)

data class MeasurementSignRequest(
    @SerializedName("signed_by_id") val signedById: Int
)

data class RequirementResponse(
    val id: Int,
    @SerializedName("checklist_id") val checklistId: Int,
    val code: String,
    val title: String,
    val description: String?,
    @SerializedName("is_mandatory") val isMandatory: Boolean
)

data class ChecklistResponse(
    val id: Int,
    val title: String,
    val description: String?,
    val requirements: List<RequirementResponse> = emptyList()
)

data class EvidenceResponse(
    val id: Int,
    @SerializedName("client_uuid") val clientUuid: String,
    @SerializedName("product_id") val productId: Int,
    @SerializedName("protocol_id") val protocolId: Int,
    @SerializedName("requirement_id") val requirementId: Int,
    @SerializedName("replaces_evidence_id") val replacesEvidenceId: Int?,
    @SerializedName("file_name") val fileName: String,
    @SerializedName("mime_type") val mimeType: String,
    @SerializedName("file_size") val fileSize: Int,
    @SerializedName("s3_key") val s3Key: String,
    @SerializedName("sha256_hash") val sha256Hash: String,
    val status: String,
    @SerializedName("uploaded_by_id") val uploadedById: Int,
    @SerializedName("uploaded_at") val uploadedAt: String
)
