package ua.proofbase.mobile.ui

import android.Manifest
import android.content.pm.PackageManager
import android.graphics.Bitmap
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import retrofit2.HttpException
import ua.proofbase.mobile.core.EvidenceUtils
import ua.proofbase.mobile.data.*
import java.io.File

private data class DraftEvidence(
    val file: File,
    val fileName: String,
    val mimeType: String,
    val fileSize: Long,
    val sha256: String,
    val capturedAtUtc: String,
    val clientUuid: String,
    val thumbnail: Bitmap?
)

@Composable
fun EvidenceSection(
    user: UserResponse,
    protocol: ProtocolResponse,
    api: ProofBaseApi,
    modifier: Modifier = Modifier
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    var requirements by remember { mutableStateOf<List<RequirementResponse>>(emptyList()) }
    var selectedReq by remember { mutableStateOf<RequirementResponse?>(null) }
    var reqMenuExpanded by remember { mutableStateOf(false) }

    var evidences by remember { mutableStateOf<List<EvidenceResponse>>(emptyList()) }
    var draft by remember { mutableStateOf<DraftEvidence?>(null) }
    var pendingCameraFile by remember { mutableStateOf<File?>(null) }

    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var statusMessage by remember { mutableStateOf<String?>(null) }

    fun buildDraft(file: File, mimeType: String): DraftEvidence = DraftEvidence(
        file = file,
        fileName = file.name,
        mimeType = mimeType,
        fileSize = file.length(),
        sha256 = EvidenceUtils.sha256Hex(file),
        capturedAtUtc = EvidenceUtils.utcNowIso(),
        clientUuid = EvidenceUtils.newClientUuid(),
        thumbnail = EvidenceUtils.loadThumbnail(file)
    )

    suspend fun reloadData() {
        loading = true
        error = null
        try {
            val checklists = api.getChecklists()
            val list = checklists.firstOrNull { it.id == protocol.checklistId }?.requirements.orEmpty()
            requirements = list
            if (selectedReq == null || list.none { it.id == selectedReq?.id }) {
                selectedReq = list.firstOrNull()
            }
            evidences = api.getEvidences(protocol.id)
        } catch (e: Exception) {
            error = "Помилка завантаження даних: ${e.message}"
        } finally {
            loading = false
        }
    }

    LaunchedEffect(protocol.id) {
        reloadData()
    }

    val takePictureLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.TakePicture()
    ) { success ->
        val file = pendingCameraFile
        pendingCameraFile = null
        if (success && file != null && file.exists() && file.length() > 0L) {
            scope.launch {
                error = null
                statusMessage = null
                draft = withContext(Dispatchers.IO) { buildDraft(file, "image/jpeg") }
            }
        } else {
            file?.delete()
        }
    }

    fun launchCamera() {
        try {
            val file = EvidenceUtils.createEvidenceFile(context, "jpg")
            pendingCameraFile = file
            val uri = EvidenceUtils.fileToUri(context, file)
            takePictureLauncher.launch(uri)
        } catch (e: Exception) {
            pendingCameraFile?.delete()
            pendingCameraFile = null
            error = "Не вдалося відкрити камеру: ${e.message}"
        }
    }

    val cameraPermissionLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            error = null
            launchCamera()
        } else {
            error = "Дозвіл на камеру не надано."
        }
    }

    val galleryLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.GetContent()
    ) { uri ->
        if (uri != null) {
            scope.launch {
                error = null
                statusMessage = null
                try {
                    draft = withContext(Dispatchers.IO) {
                        val (file, mimeType) = EvidenceUtils.copyUriToEvidenceFile(context, uri)
                        buildDraft(file, mimeType)
                    }
                } catch (e: Exception) {
                    error = "Не вдалося прочитати фото: ${e.message}"
                }
            }
        }
    }

    LazyColumn(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(10.dp)
    ) {
        item {
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(
                    modifier = Modifier.padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    Text("Новий фото-доказ стенда", style = MaterialTheme.typography.titleSmall)

                    Box(modifier = Modifier.fillMaxWidth()) {
                        OutlinedButton(
                            onClick = { reqMenuExpanded = true },
                            enabled = requirements.isNotEmpty() && !loading,
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Text(
                                selectedReq?.let { "${it.code}: ${it.title}" }
                                    ?: "Немає вимог у чеклісті #${protocol.checklistId}"
                            )
                        }
                        DropdownMenu(
                            expanded = reqMenuExpanded,
                            onDismissRequest = { reqMenuExpanded = false }
                        ) {
                            requirements.forEach { req ->
                                DropdownMenuItem(
                                    text = { Text("${req.code} — ${req.title}") },
                                    onClick = {
                                        selectedReq = req
                                        reqMenuExpanded = false
                                    }
                                )
                            }
                        }
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        OutlinedButton(
                            onClick = {
                                val granted = ContextCompat.checkSelfPermission(
                                    context,
                                    Manifest.permission.CAMERA
                                ) == PackageManager.PERMISSION_GRANTED
                                if (granted) launchCamera()
                                else cameraPermissionLauncher.launch(Manifest.permission.CAMERA)
                            },
                            enabled = !loading,
                            modifier = Modifier.weight(1f)
                        ) {
                            Text("Зробити фото")
                        }
                        OutlinedButton(
                            onClick = { galleryLauncher.launch("image/*") },
                            enabled = !loading,
                            modifier = Modifier.weight(1f)
                        ) {
                            Text("Із галереї")
                        }
                    }

                    draft?.let { current ->
                        current.thumbnail?.let { bmp ->
                            Image(
                                bitmap = bmp.asImageBitmap(),
                                contentDescription = "Прев'ю доказу",
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .height(160.dp),
                                contentScale = ContentScale.Crop
                            )
                        }
                        Text("Файл: ${current.fileName} (${current.fileSize} Б)", style = MaterialTheme.typography.bodySmall)
                        Text("UTC: ${current.capturedAtUtc}", style = MaterialTheme.typography.bodySmall)
                        Text("UUID: ${current.clientUuid}", style = MaterialTheme.typography.bodySmall)
                        Text("SHA-256: ${current.sha256.take(20)}…", style = MaterialTheme.typography.bodySmall)

                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp)
                        ) {
                            Button(
                                onClick = {
                                    val req = selectedReq ?: return@Button
                                    scope.launch {
                                        loading = true
                                        error = null
                                        statusMessage = null
                                        try {
                                            val textMedia = "text/plain".toMediaType()
                                            val fileBody = current.file.asRequestBody(current.mimeType.toMediaType())
                                            val filePart = MultipartBody.Part.createFormData("file", current.fileName, fileBody)

                                            val uploaded = api.uploadEvidence(
                                                clientUuid = current.clientUuid.toRequestBody(textMedia),
                                                productId = protocol.productId.toString().toRequestBody(textMedia),
                                                protocolId = protocol.id.toString().toRequestBody(textMedia),
                                                requirementId = req.id.toString().toRequestBody(textMedia),
                                                uploadedById = user.id.toString().toRequestBody(textMedia),
                                                file = filePart
                                            )
                                            val okHash = uploaded.sha256Hash.equals(current.sha256, ignoreCase = true)
                                            statusMessage = if (okHash) {
                                                "Доказ #${uploaded.id} завантажено. SHA-256 збігається."
                                            } else {
                                                "Доказ #${uploaded.id} завантажено, але SHA-256 відрізняється!"
                                            }
                                            draft = null
                                            evidences = api.getEvidences(protocol.id)
                                        } catch (e: HttpException) {
                                            val body = withContext(Dispatchers.IO) {
                                                e.response()?.errorBody()?.string()
                                            }
                                            error = "HTTP ${e.code()}: ${body ?: e.message()}"
                                        } catch (e: Exception) {
                                            error = "Помилка відправки (UUID збережено для повтору): ${e.message}"
                                        } finally {
                                            loading = false
                                        }
                                    }
                                },
                                enabled = !loading && selectedReq != null,
                                modifier = Modifier.weight(1f)
                            ) {
                                Text(if (loading) "Відправка…" else "Надіслати доказ")
                            }
                            TextButton(
                                onClick = {
                                    current.file.delete()
                                    draft = null
                                },
                                enabled = !loading
                            ) {
                                Text("Скасувати")
                            }
                        }
                    }
                }
            }
        }

        item {
            error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            statusMessage?.let { Text(it, color = MaterialTheme.colorScheme.primary) }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Text("Завантажені докази (${evidences.size})", style = MaterialTheme.typography.titleSmall)
                TextButton(onClick = { scope.launch { reloadData() } }, enabled = !loading) {
                    Text("Оновити")
                }
            }
        }

        items(evidences) { ev ->
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(
                    modifier = Modifier.padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(2.dp)
                ) {
                    Text("#${ev.id} ${ev.fileName} [${ev.status}]", style = MaterialTheme.typography.titleSmall)
                    Text("Вимога #${ev.requirementId} • ${ev.fileSize} Б • ${ev.mimeType}", style = MaterialTheme.typography.bodySmall)
                    Text("UUID: ${ev.clientUuid}", style = MaterialTheme.typography.bodySmall)
                    Text("SHA-256: ${ev.sha256Hash.take(20)}…", style = MaterialTheme.typography.bodySmall)
                    Text("UTC: ${ev.uploadedAt}", style = MaterialTheme.typography.bodySmall)
                }
            }
        }
    }
}
