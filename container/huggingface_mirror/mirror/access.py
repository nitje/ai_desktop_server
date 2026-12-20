ACCESS_LABELS = {
    "auto": "Nach Sichtbarkeit der Quelle",
    "admin": "Nur Administratoren",
    "users": "Alle angemeldeten Konten",
    "approval": "Freigabe erforderlich",
}

AVAILABLE = "m.status != 'deleting' AND m.current_sha IS NOT NULL"
GENERAL_MODELS = "(m.access = 'users' OR (m.access = 'auto' AND m.restricted = 0))"
USER_CATALOG = f"{AVAILABLE} AND ({GENERAL_MODELS} OR m.access = 'approval')"
APPROVED_MODEL = """(m.access = 'approval' AND EXISTS (
    SELECT 1 FROM model_access_requests a
    WHERE a.user_id = ? AND a.model_id = m.id AND a.status = 'approved'
))"""
