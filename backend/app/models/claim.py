import re
from datetime import datetime, timezone
from typing import Optional
from pydantic import BaseModel, field_validator


class SubmitClaimRequest(BaseModel):
    patientFName: str
    patientLName: str
    patientDOB: str
    nationalID: str
    policyName: str
    treatmentType: str
    medicalReport: str
    supportingDocuments: Optional[str] = None

    @field_validator("patientFName")
    @classmethod
    def validate_first_name(cls, v: str) -> str:
        clean = v.strip()
        if len(clean) < 2:
            raise ValueError("First name must be at least 2 characters")
        if len(clean) > 50:
            raise ValueError("First name cannot exceed 50 characters")
        if not re.fullmatch(r"^[A-Za-z\u0600-\u06FF\s'\-]+$", clean):
            raise ValueError("First name can only contain letters, spaces, and hyphens")
        return clean

    @field_validator("patientLName")
    @classmethod
    def validate_last_name(cls, v: str) -> str:
        clean = v.strip()
        if len(clean) < 2:
            raise ValueError("Last name must be at least 2 characters")
        if len(clean) > 50:
            raise ValueError("Last name cannot exceed 50 characters")
        if not re.fullmatch(r"^[A-Za-z\u0600-\u06FF\s'\-]+$", clean):
            raise ValueError("Last name can only contain letters, spaces, and hyphens")
        return clean

    @field_validator("patientDOB")
    @classmethod
    def validate_dob(cls, v: str) -> str:
        clean = v.strip()
        parts = re.split(r"[\/\-]", clean)
        if len(parts) != 3:
            raise ValueError("Date of birth must be in YYYY/MM/DD or YYYY/DD/MM format")
        try:
            year = int(parts[0])
            p1 = int(parts[1])
            p2 = int(parts[2])
        except ValueError:
            raise ValueError("Date of birth must contain valid numbers")

        now = datetime.now(timezone.utc)
        current_year = now.year

        if year > current_year:
            raise ValueError("Date of birth cannot be in the future")
        if year < current_year - 120:
            raise ValueError("Date of birth cannot be more than 120 years in the past")

        # Determine month and day (handles both YYYY/DD/MM and YYYY/MM/DD)
        month, day = p2, p1
        if month > 12 and day <= 12:
            month, day = p1, p2

        try:
            dob_date = datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError as e:
            raise ValueError(f"Invalid date of birth: {e}")

        if dob_date > now:
            raise ValueError("Date of birth cannot be in the future")

        return clean

    @field_validator("nationalID")
    @classmethod
    def validate_national_id(cls, v: str) -> str:
        clean = v.strip().upper()
        # National ID: 10 digits OR Passport: 9 alphanumeric characters
        is_national_id = bool(re.fullmatch(r"\d{10}", clean))
        is_passport = bool(re.fullmatch(r"[A-Z0-9]{9}", clean))
        if not (is_national_id or is_passport):
            raise ValueError(
                "nationalID must be either a 10-digit National ID or a 9-character Passport Number"
            )
        return clean

    @field_validator("treatmentType")
    @classmethod
    def validate_treatment_type(cls, v: str) -> str:
        clean = v.strip()
        if len(clean) < 3:
            raise ValueError("Treatment type must be at least 3 characters")
        return clean

    @field_validator("policyName")
    @classmethod
    def validate_policy_name(cls, v: str) -> str:
        clean = v.strip()
        if not clean:
            raise ValueError("Policy plan is required")
        return clean

    @field_validator("medicalReport")
    @classmethod
    def validate_medical_report(cls, v: str) -> str:
        clean = v.strip()
        if not clean:
            raise ValueError("Medical report is required")
        return clean


class ClaimResponse(BaseModel):
    claimId: str
    claimantID: str
    examinerID: Optional[str]
    patientFName: str
    patientLName: str
    patientDOB: str
    nationalID: Optional[str] = None
    policyName: str
    treatmentType: Optional[str]
    medicalReport: str
    supportingDocuments: Optional[str]
    examinerResponse: Optional[str] = ""
    status: str
    submittingTime: Optional[str]
