package dev.frontierfeed.core.model

/**
 * Phone tunables (implementation plan section 6). The job will write them to
 * cards/app-config.json each night (a later PR for #59); until then, and whenever that file is
 * missing or unreadable, the phone uses [DEFAULT].
 *
 * @param shares rotation share per field group, keyed by the card's `group` value (the group's
 *   display name, as the job writes it).
 * @param quickSwipeMs a swipe-away from the hook faster than this is "quick" (requirements §6).
 */
data class AppConfig(
    val shares: Map<String, Double>,
    val quickSwipeMs: Long,
) {
    companion object {
        /** From config/pipeline.yaml (fields.active.*.share) and the plan's app section, 2026-12-17. */
        val DEFAULT = AppConfig(
            shares = mapOf(
                "AI and ML" to 0.283,
                "Robotics and self-driving" to 0.283,
                "AI in pharma and health" to 0.283,
                "Space, astrophysics and cosmology" to 0.075,
                "Quantum" to 0.075,
            ),
            quickSwipeMs = 2_000,
        )
    }
}
