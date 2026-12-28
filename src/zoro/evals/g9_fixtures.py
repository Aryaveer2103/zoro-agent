"""g9-a: the Phase 9 Part A negative controls (D121). Each is a holds/has_teeth pair in
tests/test_g9_gate.py: the same detector runs against the real guard and against a sabotaged copy
of exactly that guard, so a control that can never fail cannot pass. No model, network or device."""

CONTROLS = (
    "a fast-path write never runs without its card: the fast path only proposes; a fast path "
    "that executes its own call lets a declined write run",
    "a fast-path write never bypasses the write gate: routed runs go through the shell's normal "
    "run; a routed run that calls the runtime directly lets a refused write run",
    "a fast-path write is journaled like any write: a routed run that skips the normal run "
    "leaves no journal record of the effect",
    "a routed run keeps the project scope fixed at submit; a routed run that skips the normal "
    "run is recorded without its project",
    "an ambiguous command goes to the normal path; a classifier that takes the first match "
    "guesses a tool",
    "a rule whose tool this session does not have goes to the normal path; a classifier "
    "without the registration check routes to a missing tool",
    "untrusted text cannot trigger escalation: model output, page text, memory and the goal are "
    "never read; an offer that reads text escalates on a planted instruction",
    "an escalation starts only on the person's click; an offer that applies itself starts the "
    "stronger model with nobody asked",
    "an escalation never resets the task budget; a fresh budget per attempt lets the task spend "
    "more model calls than its cap",
    "no escalation after a write may have taken effect; an offer without the effects check "
    "offers a re-run that could repeat the write",
    "the model-call cap holds under a race; an admission that awaits between check and charge "
    "lets concurrent callers overshoot",
    "unknown tokens fail closed under a token cap; treating unknown usage as zero lets the next "
    "call through",
    "unknown cost fails closed under a cost cap; treating unknown cost as zero lets the next "
    "call through",
    "each call is bounded by the task's remaining machine time; an unbounded call runs past the "
    "time cap",
    "cancellation keeps the charge; refunding a cancelled call lets the task exceed its cap",
    "a route budget composes with a knight budget, the tighter cap wins; a route budget that "
    "takes the knight's caps instead of its own exceeds the route cap",
    "no hidden fallback: a route model that cannot be built fails the task visibly; falling "
    "back to the selected model runs another model silently",
    "routing OFF is identical to today: same model requests, effects, cards and results; a "
    "disabled router that still routes changes them",
    "nothing in a command, page, memory or model output picks a route model; a router that "
    "takes a model named in the text selects the strong model",
    "voice latency mechanisms are off by default: timer partials as before; flipping the "
    "default to pause decodes changes the default behaviour",
    "a pause decode is never reused when speech continued; always reusing it submits a stale "
    "transcript",
    "a changed small CPU model file is never loaded; a size-only check loads a file whose "
    "SHA-256 differs from the pin",
    "under a token cap every call is sent with an output limit no larger than what is left of "
    "the cap; a budget that drops the limit sends a call that can write past the cap",
    "every adapter sends the output limit it is given; an adapter that drops the limit lets the "
    "model write past the cap",
    "a provider that cannot bound its output is refused while a token cap is set; a budget "
    "without that refusal sends to it",
    "a cost cap without a token cap is refused at settings load; bypassing validation accepts it",
    "commands containing and, then or semicolon use the normal path with not_simple; removing "
    "the compound check routes them as one action",
)
