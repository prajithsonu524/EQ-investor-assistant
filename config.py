"""Global constants and configuration for the EquiTie Investor Assistant."""

# Report date — treat as "today" for all upcoming/current calculations
REPORT_DATE: str = "2026-06-25"

# Gemini model
MODEL_NAME: str = "gemini-3.5-flash"

# Path prefix for CSV data files
DATA_DIR: str = "data"

# Fee types as constants to avoid magic strings throughout the codebase
FEE_TYPE_MGMT: str = "Management Fee"
FEE_TYPE_STRUCTURING: str = "Structuring Fee"
FEE_TYPE_ADMIN: str = "Admin Fee"

# Capital call / fee statuses
STATUS_PAID: str = "Paid"
STATUS_UPCOMING: str = "Upcoming"
STATUS_OVERDUE: str = "Overdue"

# Allocation statuses
ALLOC_ACTIVE: str = "Active"
ALLOC_PENDING: str = "Pending"

# Company/deal statuses
COMPANY_EXITED: str = "Exited"
COMPANY_WRITTEN_OFF: str = "Written Off"
COMPANY_ACTIVE: str = "Active"

# Tech savviness levels
SAVVINESS_HIGH: str = "High"
SAVVINESS_MEDIUM: str = "Medium"
SAVVINESS_LOW: str = "Low"

# Sentinel that prefixes the deterministic "Sources" footer appended to every
# assistant reply. Used to (a) render the footer and (b) strip it back out before
# replaying assistant turns into the model's context (see app.py).
SOURCE_FOOTER_MARKER: str = "\n\n---\n###### 📎 Sources"

# Max source IDs to list per category in the footer before collapsing to "+N more".
SOURCE_FOOTER_MAX_PER_CATEGORY: int = 10
