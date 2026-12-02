"""Employee object + roster (upgrade plan §4.1 / 阶段 1 ②).

``Employee`` is a named, constrained execution identity; ``EmployeeStore`` is where the
roster lives and how data that predates it keeps working. See ``models`` for the field
provenance table and ``store`` for the path/format/migration rules.
"""

from .models import (
    EMPLOYEE_ID_RE,
    FIELD_SOURCES,
    Budget,
    ChannelBinding,
    Employee,
    EmployeeError,
    ModelResolution,
    WorkHours,
    WorkWindow,
    resolve_model,
    resolved_view,
)
from .store import EmployeeStore

__all__ = [
    "EMPLOYEE_ID_RE",
    "FIELD_SOURCES",
    "Budget",
    "ChannelBinding",
    "Employee",
    "EmployeeError",
    "EmployeeStore",
    "ModelResolution",
    "WorkHours",
    "WorkWindow",
    "resolve_model",
    "resolved_view",
]
