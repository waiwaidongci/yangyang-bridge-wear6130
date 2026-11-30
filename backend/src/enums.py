from enum import StrEnum


class Role(StrEnum):
    ANALYST = "analyst"
    REVIEWER = "reviewer"
    READER = "reader"


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Verdict(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class ResurveyState(StrEnum):
    OPEN = "open"
    ASSESSED = "assessed"


class Rollover(StrEnum):
    ADOPT = "adopt"
    RETAIN = "retain"
    INSUFFICIENT = "insufficient_evidence"
