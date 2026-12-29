"""Recording admin actions in the history (adminops.AuditLog)."""

from .models import AuditLog


def _state(value):
    if value is None:
        return {}
    if isinstance(value, dict):
        return {k: (v if isinstance(v, (str, int, float, bool, type(None), list, dict)) else str(v))
                for k, v in value.items()}
    return {'value': str(value)}


def record(*, actor, action: str, obj=None, before=None, after=None, reason: str = '', extra: dict | None = None,
           object_type: str = '', object_id='') -> AuditLog:
    """Add one history entry. `obj` gives the record type and id; before/after are dicts or plain values."""
    if obj is not None:
        object_type = object_type or obj._meta.model_name
        object_id = object_id or obj.pk
    return AuditLog.objects.create(
        actor=actor if getattr(actor, 'pk', None) else None, action=action[:200], object_type=object_type[:40],
        object_id=str(object_id or '')[:40], before=_state(before), after=_state(after), reason=(reason or '')[:4000],
        metadata=_state(extra or {}),
    )


def mark_opened(admin, kind: str, object_id, field: str) -> None:
    """An admin opened a private document (approving needs every document opened first)."""
    from .models import DocumentView

    DocumentView.objects.update_or_create(admin=admin, kind=kind, object_id=str(object_id), field=field)


def unopened(admin, kind: str, object_id, fields) -> list[str]:
    from .models import DocumentView

    fields = list(fields)
    seen = set(DocumentView.objects.filter(admin=admin, kind=kind, object_id=str(object_id), field__in=fields)
               .values_list('field', flat=True))
    return [f for f in fields if f not in seen]
