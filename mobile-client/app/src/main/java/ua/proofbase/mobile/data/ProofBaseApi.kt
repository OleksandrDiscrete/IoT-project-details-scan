package ua.proofbase.mobile.data

import okhttp3.OkHttpClient
import okhttp3.logging.HttpLoggingInterceptor
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import retrofit2.http.Field
import retrofit2.http.FormUrlEncoded
import retrofit2.http.GET
import retrofit2.http.POST

interface ProofBaseApi {
    @FormUrlEncoded
    @POST("/api/v1/auth/login")
    suspend fun login(
        @Field("username") email: String,
        @Field("password") password: String
    ): TokenResponse

    @GET("/api/v1/auth/me")
    suspend fun me(): UserResponse

    @GET("/api/v1/products/by-qr/{qr_code}")
    suspend fun getProductByQr(
        @retrofit2.http.Path("qr_code") qrCode: String
    ): ProductResponse

    @GET("/api/v1/protocols/")
    suspend fun getProtocols(
        @retrofit2.http.Query("product_id") productId: Int
    ): List<ProtocolResponse>

    @GET("/api/v1/protocols/{protocol_id}/measurements")
    suspend fun getMeasurements(
        @retrofit2.http.Path("protocol_id") protocolId: Int
    ): List<MeasurementResponse>

    @POST("/api/v1/protocols/{protocol_id}/measurements/{measurement_id}/sign")
    suspend fun signMeasurement(
        @retrofit2.http.Path("protocol_id") protocolId: Int,
        @retrofit2.http.Path("measurement_id") measurementId: Int,
        @retrofit2.http.Body body: MeasurementSignRequest
    ): MeasurementResponse

    @GET("/api/v1/checklists/")
    suspend fun getChecklists(): List<ChecklistResponse>

    @GET("/api/v1/evidences/")
    suspend fun getEvidences(
        @retrofit2.http.Query("protocol_id") protocolId: Int
    ): List<EvidenceResponse>

    @retrofit2.http.Multipart
    @POST("/api/v1/evidences/")
    suspend fun uploadEvidence(
        @retrofit2.http.Part("client_uuid") clientUuid: okhttp3.RequestBody,
        @retrofit2.http.Part("product_id") productId: okhttp3.RequestBody,
        @retrofit2.http.Part("protocol_id") protocolId: okhttp3.RequestBody,
        @retrofit2.http.Part("requirement_id") requirementId: okhttp3.RequestBody,
        @retrofit2.http.Part("uploaded_by_id") uploadedById: okhttp3.RequestBody,
        @retrofit2.http.Part file: okhttp3.MultipartBody.Part
    ): EvidenceResponse

}

object ApiClient {
    // Для Android Emulator: "http://10.0.2.2:8000/"
    // Для реального телефону в тій самій Wi-Fi: "http://<IP_ТВОГО_ПК>:8000/"
    const val DEFAULT_BASE_URL = "http://10.0.2.2:8000/"

    fun create(baseUrl: String = DEFAULT_BASE_URL, tokenProvider: () -> String?): ProofBaseApi {
        val logging = HttpLoggingInterceptor().apply {
            level = HttpLoggingInterceptor.Level.BASIC
        }
        val client = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val token = tokenProvider()
                val req = if (!token.isNullOrBlank()) {
                    chain.request().newBuilder()
                        .addHeader("Authorization", "Bearer $token")
                        .build()
                } else {
                    chain.request()
                }
                chain.proceed(req)
            }
            .addInterceptor(logging)
            .build()

        return Retrofit.Builder()
            .baseUrl(if (baseUrl.endsWith("/")) baseUrl else "$baseUrl/")
            .client(client)
            .addConverterFactory(GsonConverterFactory.create())
            .build()
            .create(ProofBaseApi::class.java)
    }
}
