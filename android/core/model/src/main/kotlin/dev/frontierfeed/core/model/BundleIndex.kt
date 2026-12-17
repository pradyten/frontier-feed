package dev.frontierfeed.core.model

import kotlinx.serialization.Serializable

/**
 * cards/index.json, written by the nightly job (backend/frontier_feed/job.py, Publish):
 * {"bundles": [{"date": "YYYY-MM-DD", "key": "bundles/YYYY-MM-DD.json", "cards": n}, ...]}
 */
@Serializable
data class BundleIndex(val bundles: List<BundleRef> = emptyList())

@Serializable
data class BundleRef(val date: String, val key: String, val cards: Int = 0)
