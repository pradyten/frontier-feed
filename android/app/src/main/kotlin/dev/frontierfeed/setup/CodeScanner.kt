package dev.frontierfeed.setup

import android.content.Context
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning

/**
 * The Google code scanner (play-services-code-scanner). The camera screen belongs to Google Play
 * services, which hands back only the decoded text, so this app needs no camera permission and no
 * camera code; images are processed on the phone. QR codes only.
 */
object CodeScanner {
    /**
     * Starts a scan. Exactly one callback runs: [onCode] with the text, [onCancel] if the reader
     * backs out, or [onUnavailable] if the scanner can't run (no Play services, module not yet
     * downloaded, camera refused to Play services). The error itself isn't shown or logged.
     */
    fun scan(context: Context, onCode: (String) -> Unit, onCancel: () -> Unit, onUnavailable: () -> Unit) {
        val options = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
        val task = try {
            GmsBarcodeScanning.getClient(context, options).startScan()
        } catch (_: RuntimeException) {
            onUnavailable()
            return
        }
        task.addOnSuccessListener { barcode -> barcode.rawValue?.let(onCode) ?: onUnavailable() }
            .addOnCanceledListener { onCancel() }
            .addOnFailureListener { onUnavailable() }
    }
}
