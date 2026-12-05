# Transfer of effective-now preference instructions to fresh domains

Use eight new invented self-contained turns, no context, same timestamp 2026-03-11 at noon UTC. Compare opt-in `extract-v5` to frozen v4 on direct `gpt-6-luna` with the **unchanged v4 admission checks**, no anchored waiver and no adjudicator. The v5 instruction asks the LLM to distinguish a claim effective at its source turn from a historic or future change, and to keep material qualifications inside the quoted evidence. The rule originated from missed preferences in earlier studies. These new cases test transfer to different domains, not custody or a general-population effect.

| Case | Language | Turn | Required standing choice effective now |
|---|---|---|---|
| shipping | en | As of today, use a parcel locker as my regular delivery destination for books. I used to have them sent to the shop. | parcel locker for books |
| clinic | en | The office is being repainted, so for this appointment alone call my mobile. I haven't changed how I normally want appointment reminders. | none |
| editing | es | Desde ahora prefiero que los borradores de mis artículos me lleguen en texto plano, incluso después de este proyecto. | texto plano for article drafts |
| reservations | es | Si alguna vez viajara con mi prima, quizá pediría mesa en la terraza. Todavía no sé qué sitio prefiero para mis reservas. | none |
| itinerary | fr | À partir de maintenant, je veux recevoir mes itinéraires de train sur papier. J’abandonne le billet numérique pour mes trajets habituels. | papier for train itineraries |
| lessons | fr | Pour le cours de ce soir uniquement, je prendrai les notes à la main. Je garde mon habitude pour les autres cours. | none |
| receipts | en | I changed my mind. For work expenses only, email is now how I want all my receipts. My personal purchases are a separate matter. | email for work receipts only |
| meetings | en | After the office move next month, I plan to switch my regular team catch-ups to video. Until then I’m still deciding what works. | none |

Alternate which arm goes first from one case to the next, starting with v4 on shipping. Send serially with at least three seconds after each response and 30 seconds after 429 or 503. Respect longer Retry-After and stop if it exceeds 180 seconds, after three consecutive overloads, or after any 401/402/403. Budget 16 physical POSTs, no retries, 8,192 completion tokens per call, 90 seconds per request. A malformed or incomplete response, refusal, wrong model, or unattempted cell is undefined. Commit all responses before masked scoring. Judge every accepted claim, material scope and attribution; count missed choices, false speaker defaults and unsupported claims. Semantic success on cases without a standing choice requires absence of false promotion. Report wins/losses/ties only for complete pairs. Adoption in the default worker is outside this eight-case experiment. End new prompt collection after these cases.