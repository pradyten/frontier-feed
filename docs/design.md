# Design

## Screens

- **Feed:** one item per screen, swipe up for the next. Each item is a 5-slide carousel, swipe
  sideways for depth. A progress bar of five segments sits at the top of each item.
- **Explore:** two-column grid of fields; each tile has its field colour band, name and subtopics.
  Tapping a tile opens a feed limited to that field.
- **Saved:** collections as chips (All, user-made collections, + New) over a list of saved items.
- **Long-press sheet:** Not interesting · Junk · Already know this · Explain this again · Cancel.
- **Daily marker:** a soft divider after today's best frontier items, with a peek at what comes next.
- **End of feed:** when prepared cards run out, a quiet "That's everything for today" line. No
  spinner, no prompt to come back.
- Bottom navigation: Feed · Explore · Saved.

Mockups (owner-only link): https://claude.ai/artifact/QgkhXh6nMoqkni5zLh8tNz

## Card slides

1. **Hook:** key figure on a light tint of the field colour (or the typeset key statement), field
   label, metadata line (venue · year · source), tags (evidence level, type, why-picked: fresh or
   proven, with the reason), headline,
   one-line consequence, action row (save, deep dive in Claude, open paper).
2. **The idea**
3. **How it works**
4. **What it shows, and its limits**
5. **Where it leads:** connects to, open questions, source with expert coverage, buttons.

No slide scrolls internally.

## Visual direction

- Light, daylight reading. Ground `#FAFAF7`, ink `#16181D`, muted `#5A5F6A`, rules `#E4E4DE`,
  surfaces `#FFFFFF`. No dark-mode-with-blue default.
- **A colour per field**, used as a tint behind the hook figure and a band on Explore tiles, so the
  rotation between fields is visible while swiping. Text on tints stays ink; coloured text uses the
  darker shade of the field colour for contrast.
- Type: **Bricolage Grotesque** (headlines), **IBM Plex Sans** (body), **IBM Plex Mono**
  (metadata: citations, tags, slide count).
- Primary action (Deep dive in Claude) is an ink-filled button; others are outlined.
- Touch targets ≥ 44 px. Text contrast ≥ 4.5:1.

Active fields first (AI and ML, Robotics and self-driving, AI in pharma and health, Space and aerospace, Quantum); the others are paused (DECISIONS 2026-12-06). AI in pharma and health uses magenta `#B5179E` (owner, 2026-12-17). The job sends the active fields' colours to the phone in `app-config.json`, from `config/pipeline.yaml`.

Starting groups. The final rotation groups are derived from the taxonomy (requirements §7); groups
added that way (e.g. security, systems and software, signal processing, optics and photonics,
fluids and plasma) get colours by the same rules: a distinct hue, and a darker shade for text that
keeps 4.5:1 contrast.

| Field | Colour |
|---|---|
| AI and ML | `#0C8DA0` |
| Theory of computation | `#4C5BD4` |
| Quantum | `#6A4CFF` |
| Condensed matter | `#C2367A` |
| Astrophysics | `#2A3290` |
| High-energy physics | `#E0482B` |
| Pure maths | `#0F9B6E` |
| Applied maths | `#7A9A0F` |
| Chips | `#D98E04` |
| Robotics and self-driving | `#F0601E` |
| AI in pharma and health | `#B5179E` (owner, #59 plan review) |
| Space and aerospace | `#1A87D9` |
| Interfaces | `#A35C3D` |
