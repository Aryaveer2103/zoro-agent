from enum import StrEnum


class ActionRisk(StrEnum):
    READ = "read"
    LOCAL_WRITE = "local_write"
    EXTERNAL_WRITE = "external_write"
    DESTRUCTIVE = "destructive"
    FINANCIAL = "financial"
    SECURITY_SENSITIVE = "security_sensitive"
