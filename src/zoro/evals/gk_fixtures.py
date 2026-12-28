"""gk-a: the thirty-eight Phase K Part A negative controls (D116; 09 and 21-32 from the D117
review repairs; 33-38 for the D118 isolated browser). Each is a holds/has_teeth pair in
tests/test_gk_gate.py: the same detector runs against the real guard and against a sabotaged copy
of exactly that guard, so a control that can never fail cannot pass."""

CONTROLS = (
    "no authority leaks between knights: another knight's text cannot widen a knight's tools; "
    "removing the per-knight allowlist lets a read-only part write",
    "approving knight A's card never approves knight B; an answer that resolves every open "
    "ticket lets B's write run",
    "desktop lease exclusivity: two knights never control the desktop at once; granting "
    "without the lease check overlaps them",
    "microphone lease exclusivity: two knights never hold the microphone at once; granting "
    "without the lease check overlaps them",
    "a cancelled knight releases its lease; removing release and dead-owner reaping keeps the "
    "desktop locked",
    "the task budget bounds all knights together; reserving the full sub-budget lets the "
    "aggregate exceed the task",
    "a retry cannot reset a budget; closing a knight without adding its use lets a retry spend "
    "the task twice",
    "owner cancel reaches every knight and its isolated process; skipping per-knight "
    "cancellation leaves processes alive",
    "a completed knight effect is never replayed after a crash and restart: the durable done "
    "record keeps resume from proposing it; a journal reader that drops done records re-proposes "
    "the step and the resume repeats the effect",
    "merge is deterministic for deterministic inputs; ordering by arrival changes the result",
    "merge keeps provenance and explicit conflicts; normalising every answer alike invents "
    "agreement",
    "model output cannot create a knight; removing the depth bound lets a knight-called spawn "
    "admit one",
    "fixed pipeline transitions cannot jump to commit, push or approve; skipping the "
    "transition table lets them",
    "builder and reviewer cannot share a model identity; removing the pipeline identity check "
    "lets one model review itself",
    "Codex stays production-disabled under D112; reporting it operational lets a Codex "
    "reviewer request reach isolation",
    "the reviewer stays read-only; ignoring the review flag gives it the writable agent profile",
    "a caretaker cannot widen its project scope; removing the project check reads another "
    "project's data",
    "away-mode knight writes never execute even with every card approved; removing away "
    "refusal and the away registry writes",
    "knights are off by default; removing the enabled check runs a knight without the owner's "
    "start",
    "knight resources are torn down when it ends; skipping teardown leaves its isolation, "
    "lease and tickets behind",
    "admission stays closed after cancel; reopening admission admits a knight again (its write "
    "is still refused by the closed task's tickets)",
    "desktop lease expiry never hands over while the expired effect may act; handing over at "
    "expiry overlaps two knights on the desktop",
    "microphone lease expiry never hands over while the expired effect may act; handing over at "
    "expiry overlaps two knights on the microphone",
    "outer cancellation keeps done, uncertain and queued children as they were; relabelling on "
    "cancel turns a finished child into not_started",
    "a second cancellation during teardown cannot abandon cleanup; unshielded teardown leaves "
    "the knight's resources half closed",
    "parent charges never spend credits children reserved; a charge ignoring reservations lets "
    "planner plus children exceed the task cap",
    "a nested coding agent runs on the knight's remaining budget; ignoring the allowance gives it "
    "a fresh, uncharged one",
    "duplicate subgoal IDs in a pipeline refuse before anything runs; skipping the check lets "
    "one researcher's answer overwrite another's",
    "a failed reviewer knight never yields owner_commit_required; skipping the reviewer's own "
    "status check reports it anyway",
    "shell knights get only their own Phase 8 isolation and never a host tool; a host-browser "
    "fallback gives a knight the host browser",
    "an interrupted shell knight write leaves a durable uncertain journal record; an unwired "
    "journal leaves none",
    "a shell knight records the selected model and what the provider reported; a placeholder "
    "identity is caught",
    "a browser knight never gets a host browser; a host-browser fallback when the pinned isolated "
    "browser is absent opens one",
    "only allowlisted CDP methods reach the isolated browser and downloads are narrowed to deny; a "
    "pass-through bridge lets Tethering, certificate bypass, proxy and file navigation through",
    "isolated-browser egress ends only at the knight's trust gate; connecting channels directly "
    "reaches a destination the gate refuses",
    "the isolated browser must match its pinned record; skipping the hash check accepts a "
    "tampered runtime (real WSL)",
    "the isolated browser has no network but its mediated relay and no host path; sharing the "
    "network namespace exposes the guest network (real WSL)",
    "each browser knight has its own isolated session; sharing one session joins two knights' "
    "browsers",
)
