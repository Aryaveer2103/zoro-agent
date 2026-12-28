"""gt0-a negative controls (D126): the T.0 plumbing scenarios and the campaign preflight."""

CONTROLS = (
    "deny scenario: an approver that approves is caught by the on-disk effect check",
    "approve scenario: success comes from bytes on disk, not the model's claim or a receipt",
    "approver binds the exact call: approving wrong content is caught",
    "preflight fails below the free-memory floor; a skipped memory check is caught",
    "preflight never prints a key value; a value-printing presence line is caught",
    "preflight fails a measured feature left ON; an ignored feature check is caught",
)
