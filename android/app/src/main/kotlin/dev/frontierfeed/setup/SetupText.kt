package dev.frontierfeed.setup

import dev.frontierfeed.core.model.SetupPayload.Problem
import dev.frontierfeed.core.sync.CheckStatus
import dev.frontierfeed.core.sync.FailReason
import dev.frontierfeed.core.sync.SetupCheck

/** Every word the set-up screen shows about codes and checks, in one place (and unit-tested). */
object SetupText {
    fun problem(p: Problem): String = when (p) {
        Problem.TOO_LONG -> "That's too long to be a set-up code. Copy only the code the script shows."
        Problem.NOT_A_SETUP_CODE -> "That isn't a Frontier Feed set-up code."
        Problem.UNKNOWN_FIELD, Problem.UNSUPPORTED_VERSION ->
            "This set-up code comes from a different version of the script. Make it again with the script that matches this app."
        Problem.BAD_ACCOUNT_ID -> "The account ID in the code isn't valid. Make the code again."
        Problem.BAD_CARDS_TOKEN -> "The cards token in the code isn't valid. Make the code again."
        Problem.BAD_SYNC_TOKEN -> "The sync token in the code isn't valid. Make the code again."
        Problem.SAME_BUCKET -> "Both tokens point at the same bucket. The cards and sync tokens each need their own bucket."
        Problem.BAD_EXPIRY -> "The renewal date in the code isn't a valid date. Make the code again."
        Problem.EXPIRED -> "This code's renewal date has passed. Make new tokens and a new code."
    }

    fun label(c: SetupCheck): String = when (c) {
        SetupCheck.CARDS_READ -> "Cards token can read the cards bucket"
        SetupCheck.SYNC_READ_WRITE -> "Sync token can write and read the sync bucket"
        SetupCheck.CARDS_READ_ONLY -> "Cards token can't write"
        SetupCheck.BUCKETS_SEPARATE -> "Each token reaches only its own bucket"
    }

    /** A short status word, so a check's state never depends on colour alone. */
    fun status(s: CheckStatus): String = when (s) {
        CheckStatus.Pending -> "Waiting"
        CheckStatus.Passed -> "Passed"
        is CheckStatus.Failed -> "Failed"
        CheckStatus.Skipped -> "Not run"
    }

    fun failure(f: CheckStatus.Failed): String = when (f.reason) {
        FailReason.TOKEN_REFUSED -> "Storage refused this token. It may be mistyped, revoked or missing a permission. Make a new code."
        FailReason.BUCKET_NOT_FOUND -> "The bucket named in the code doesn't exist. Check the bucket name and make the code again."
        FailReason.CARDS_TOKEN_CAN_WRITE -> "The cards token can write. Recreate it as Object Read only, then make a new code."
        FailReason.TOKEN_REACHES_OTHER_BUCKET -> "A token can reach the other bucket. Limit each token to its one bucket, then make a new code."
        FailReason.PROBE_MISMATCH -> "Storage gave back something different from what was written. Try again."
        FailReason.NETWORK -> "Couldn't reach storage. Check the connection and try again."
        FailReason.SERVER_ERROR -> "Storage answered with an error${f.httpStatus?.let { " (HTTP $it)" } ?: ""}. Try again in a few minutes."
    }

    const val SCANNER_UNAVAILABLE = "The scanner isn't available on this phone right now. Paste the code instead."
    const val SAVE_FAILED = "The checks passed, but the phone couldn't store the tokens. Try again."
}
