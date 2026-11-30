# GPU shutdown acceptance gate

The currently inspected OmniVoice runtime exposes liveness, readiness and individual job state but no global activity/drain contract. Do not issue automatic Salad STOP based on local queue emptiness, /healthz, or /readyz alone.

Required before enabling auto-stop:
- Dedicated digest-pinned worker and authenticated runtime-wide queued/running generation and voice-design activity reporting.
- A drain operation that atomically blocks new admissions and confirms all active remote generation/design activity is finished.
- Local queue and pending Drive delivery checks, including interrupted or ambiguous work, under serialized lifecycle ownership.
- 60-second continuous idle window; recheck both local and remote state immediately before STOP.
- Persist stop intent before management API mutation and reconcile uncertain responses without blindly repeating requests.
- Tests for active design preview, unknown state, late submission, lost acknowledgement, and dispatcher restart.

The web dispatcher now checks actual model readiness at /readyz before claiming jobs. This change does not alter or rebuild the GPU image. The activity/drain endpoint requires a compatible runtime release and live acceptance before automatic shutdown is enabled. Active remote cancellation also remains unsupported.
