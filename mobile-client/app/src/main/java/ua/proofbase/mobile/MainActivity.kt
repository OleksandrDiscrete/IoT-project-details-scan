package ua.proofbase.mobile

import android.Manifest
import android.content.pm.PackageManager
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import kotlinx.coroutines.launch
import ua.proofbase.mobile.core.TokenStore
import ua.proofbase.mobile.data.*
import ua.proofbase.mobile.ui.EvidenceSection
import ua.proofbase.mobile.ui.QrScannerView

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val tokenStore = TokenStore(applicationContext)

        setContent {
            MaterialTheme {
                Surface(modifier = Modifier.fillMaxSize()) {
                    ProofBaseApp(tokenStore)
                }
            }
        }
    }
}

@Composable
private fun ProofBaseApp(tokenStore: TokenStore) {
    val scope = rememberCoroutineScope()
    var baseUrl by remember { mutableStateOf(ApiClient.DEFAULT_BASE_URL) }
    var email by remember { mutableStateOf("ulya@proofbase.ua") }
    var password by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var user by remember { mutableStateOf<UserResponse?>(null) }

    val api = remember(baseUrl) {
        ApiClient.create(baseUrl) { tokenStore.getToken() }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .statusBarsPadding()
            .navigationBarsPadding()
            .padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        if (user == null) {
            Text("ProofBase Mobile", style = MaterialTheme.typography.headlineMedium)

            OutlinedTextField(
                value = baseUrl,
                onValueChange = { baseUrl = it },
                label = { Text("Server URL") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true
            )
            OutlinedTextField(
                value = email,
                onValueChange = { email = it },
                label = { Text("Email") },
                modifier = Modifier.fillMaxWidth(),
                singleLine = true
            )
            OutlinedTextField(
                value = password,
                onValueChange = { password = it },
                label = { Text("Пароль") },
                visualTransformation = PasswordVisualTransformation(),
                modifier = Modifier.fillMaxWidth(),
                singleLine = true
            )

            error?.let {
                Text(it, color = MaterialTheme.colorScheme.error)
            }

            Button(
                onClick = {
                    scope.launch {
                        loading = true
                        error = null
                        try {
                            val token = api.login(email.trim(), password)
                            tokenStore.saveToken(token.accessToken)
                            user = api.me()
                        } catch (e: Exception) {
                            error = "Помилка входу: ${e.message}"
                        } finally {
                            loading = false
                        }
                    }
                },
                enabled = !loading && email.isNotBlank() && password.isNotBlank(),
                modifier = Modifier.fillMaxWidth()
            ) {
                Text(if (loading) "Вхід..." else "Увійти")
            }
        } else {
            WorkspaceScreen(
                user = user!!,
                api = api,
                onLogout = {
                    tokenStore.clear()
                    user = null
                }
            )
        }
    }
}

@Composable
private fun ColumnScope.WorkspaceScreen(
    user: UserResponse,
    api: ProofBaseApi,
    onLogout: () -> Unit
) {
    val scope = rememberCoroutineScope()
    val context = LocalContext.current

    var qrCode by remember { mutableStateOf("QR-PB-0001") }
    var product by remember { mutableStateOf<ProductResponse?>(null) }
    var protocols by remember { mutableStateOf<List<ProtocolResponse>>(emptyList()) }
    var selectedProtocol by remember { mutableStateOf<ProtocolResponse?>(null) }
    var measurements by remember { mutableStateOf<List<MeasurementResponse>>(emptyList()) }
    var statusMessage by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(false) }
    var showScanner by remember { mutableStateOf(false) }

    fun lookupQr(code: String) {
        val trimmed = code.trim()
        if (trimmed.isBlank()) return
        qrCode = trimmed
        scope.launch {
            loading = true
            error = null
            statusMessage = null
            try {
                val p = api.getProductByQr(trimmed)
                product = p
                protocols = api.getProtocols(p.id)
                if (protocols.isEmpty()) {
                    statusMessage = "Для виробу немає протоколів."
                }
            } catch (e: Exception) {
                product = null
                protocols = emptyList()
                error = "Не вдалося знайти виріб: ${e.message}"
            } finally {
                loading = false
            }
        }
    }

    val cameraPermissionLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            error = null
            showScanner = true
        } else {
            error = "Дозвіл на камеру не надано. Введи QR-код вручну."
        }
    }

    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(user.fullName, style = MaterialTheme.typography.titleMedium)
            Text("${user.role} • ${user.email}", style = MaterialTheme.typography.bodySmall)
        }
        TextButton(onClick = onLogout) {
            Text("Вийти")
        }
    }

    HorizontalDivider()

    if (selectedProtocol == null) {
        if (showScanner) {
            Text("Наведи камеру на QR-код виробу", style = MaterialTheme.typography.titleSmall)
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f)
            ) {
                QrScannerView(
                    onQrScanned = { scanned ->
                        showScanner = false
                        lookupQr(scanned)
                    },
                    onError = { msg ->
                        showScanner = false
                        error = msg
                    }
                )
            }
            OutlinedButton(
                onClick = { showScanner = false },
                modifier = Modifier.fillMaxWidth()
            ) {
                Text("Закрити сканер")
            }
        } else {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                OutlinedTextField(
                    value = qrCode,
                    onValueChange = { qrCode = it },
                    label = { Text("QR-код виробу") },
                    modifier = Modifier.weight(1f),
                    singleLine = true
                )
                Button(
                    onClick = { lookupQr(qrCode) },
                    enabled = !loading && qrCode.isNotBlank(),
                    modifier = Modifier.padding(top = 8.dp)
                ) {
                    Text("Знайти")
                }
            }

            OutlinedButton(
                onClick = {
                    val hasPermission = ContextCompat.checkSelfPermission(
                        context,
                        Manifest.permission.CAMERA
                    ) == PackageManager.PERMISSION_GRANTED
                    if (hasPermission) {
                        error = null
                        showScanner = true
                    } else {
                        cameraPermissionLauncher.launch(Manifest.permission.CAMERA)
                    }
                },
                enabled = !loading,
                modifier = Modifier.fillMaxWidth()
            ) {
                Text("Сканувати QR камерою")
            }

            error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            statusMessage?.let { Text(it) }

            product?.let { p ->
                Card(modifier = Modifier.fillMaxWidth()) {
                    Column(modifier = Modifier.padding(12.dp)) {
                        Text(p.name, style = MaterialTheme.typography.titleMedium)
                        Text("S/N: ${p.serialNumber} • QR: ${p.qrCode}")
                    }
                }
            }

            LazyColumn(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                items(protocols) { proto ->
                    Card(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable {
                                selectedProtocol = proto
                                statusMessage = null
                                scope.launch {
                                    loading = true
                                    error = null
                                    try {
                                        measurements = api.getMeasurements(proto.id)
                                    } catch (e: Exception) {
                                        error = "Помилка завантаження вимірювань: ${e.message}"
                                    } finally {
                                        loading = false
                                    }
                                }
                            }
                    ) {
                        Column(modifier = Modifier.padding(12.dp)) {
                            Text("#${proto.id} ${proto.title}", style = MaterialTheme.typography.titleSmall)
                            Text("Статус: ${proto.status}")
                            Text("T: [${proto.minTempC ?: "-"}..${proto.maxTempC ?: "-"}] °C • I: [${proto.minCurrentA ?: "-"}..${proto.maxCurrentA ?: "-"}] A")
                        }
                    }
                }
            }
        }
    } else {
        val proto = selectedProtocol!!
        var activeTab by remember(proto.id) { mutableStateOf(0) }

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween
        ) {
            TextButton(onClick = {
                selectedProtocol = null
                measurements = emptyList()
                error = null
                statusMessage = null
            }) {
                Text("← Назад до протоколів")
            }
            if (activeTab == 0) {
                TextButton(onClick = {
                    scope.launch {
                        loading = true
                        error = null
                        statusMessage = null
                        try {
                            measurements = api.getMeasurements(proto.id)
                        } catch (e: Exception) {
                            error = "Помилка оновлення: ${e.message}"
                        } finally {
                            loading = false
                        }
                    }
                }) {
                    Text("Оновити")
                }
            }
        }

        Text("#${proto.id} ${proto.title} (${proto.status})", style = MaterialTheme.typography.titleMedium)

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            if (activeTab == 0) {
                Button(onClick = { activeTab = 0 }, modifier = Modifier.weight(1f)) {
                    Text("Вимірювання")
                }
                OutlinedButton(onClick = { activeTab = 1 }, modifier = Modifier.weight(1f)) {
                    Text("Докази")
                }
            } else {
                OutlinedButton(onClick = { activeTab = 0 }, modifier = Modifier.weight(1f)) {
                    Text("Вимірювання")
                }
                Button(onClick = { activeTab = 1 }, modifier = Modifier.weight(1f)) {
                    Text("Докази")
                }
            }
        }

        if (activeTab == 0) {
            error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            statusMessage?.let { Text(it, color = MaterialTheme.colorScheme.primary) }

            LazyColumn(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                items(measurements) { m ->
                    Card(modifier = Modifier.fillMaxWidth()) {
                        Column(
                            modifier = Modifier.padding(12.dp),
                            verticalArrangement = Arrangement.spacedBy(4.dp)
                        ) {
                            Text("Вимірювання #${m.id} • ${m.deviceId}", style = MaterialTheme.typography.titleSmall)
                            Text("T = ${m.temperatureC} °C | I = ${m.currentA} A")
                            Text("Межі: ${if (m.isWithinLimits) "У нормі" else "ПОЗА МЕЖАМИ"}")
                            Text("UTC: ${m.measuredAt}", style = MaterialTheme.typography.bodySmall)

                            if (m.isSigned) {
                                Text("Підписано (BR-3)", color = MaterialTheme.colorScheme.primary)
                            } else {
                                Button(
                                    onClick = {
                                        scope.launch {
                                            loading = true
                                            error = null
                                            statusMessage = null
                                            try {
                                                val updated = api.signMeasurement(
                                                    protocolId = proto.id,
                                                    measurementId = m.id,
                                                    body = MeasurementSignRequest(signedById = user.id)
                                                )
                                                measurements = measurements.map {
                                                    if (it.id == updated.id) updated else it
                                                }
                                                statusMessage = "Вимірювання #${m.id} підписано."
                                            } catch (e: Exception) {
                                                error = "Помилка підпису: ${e.message}"
                                            } finally {
                                                loading = false
                                            }
                                        }
                                    },
                                    enabled = !loading
                                ) {
                                    Text("Підписати (BR-3)")
                                }
                            }
                        }
                    }
                }
            }
        } else {
            EvidenceSection(
                user = user,
                protocol = proto,
                api = api,
                modifier = Modifier.weight(1f)
            )
        }
    }
}
