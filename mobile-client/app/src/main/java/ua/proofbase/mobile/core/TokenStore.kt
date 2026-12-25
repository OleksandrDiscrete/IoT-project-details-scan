package ua.proofbase.mobile.core

import android.content.Context
import ua.proofbase.mobile.data.ApiClient

class TokenStore(context: Context) {
    private val prefs = context.getSharedPreferences("proofbase_auth", Context.MODE_PRIVATE)

    fun saveToken(token: String) {
        prefs.edit().putString("access_token", token).apply()
    }

    fun getToken(): String? = prefs.getString("access_token", null)

    fun saveBaseUrl(url: String) {
        prefs.edit().putString("base_url", url.trim()).apply()
    }

    fun getBaseUrl(): String =
        prefs.getString("base_url", ApiClient.DEFAULT_BASE_URL) ?: ApiClient.DEFAULT_BASE_URL

    fun clear() {
        prefs.edit().remove("access_token").apply()
    }
}
