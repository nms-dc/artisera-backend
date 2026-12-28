import uuid

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from inquiries.models import Customer
from .fields import AUDIT_FIELDS, display, raw
from .middleware import current_note, current_user
from .models import CustomerAuditEntry

Kind = CustomerAuditEntry.Kind


@receiver(pre_save, sender=Customer)
def snapshot_before_save(sender, instance, update_fields=None, **kwargs):
    if instance._state.adding:
        instance._audit_old = None
        return
    fields = [f for f in AUDIT_FIELDS if update_fields is None or f in update_fields]
    instance._audit_fields = fields
    instance._audit_old = (
        Customer.objects.filter(pk=instance.pk).values(*fields).first()
        if fields
        else None
    )


@receiver(post_save, sender=Customer)
def record_after_save(sender, instance, created, **kwargs):
    user = current_user()
    if created:
        CustomerAuditEntry.objects.create(
            customer=instance, kind=Kind.CREATED, user=user
        )
        return
    old = getattr(instance, "_audit_old", None)
    if not old:
        return
    note, batch = current_note(), uuid.uuid4()  # one save = one batch = one entry
    rows = []
    for attr in instance._audit_fields:
        before, after = display(attr, old[attr]), display(attr, raw(instance, attr))
        if before != after:
            rows.append(
                CustomerAuditEntry(
                    customer=instance,
                    kind=Kind.CHANGED,
                    field=attr,
                    old_value=before,
                    new_value=after,
                    user=user,
                    batch=batch,
                    note=note,
                )
            )
    if not rows and note:  # no value change, but a note
        rows.append(
            CustomerAuditEntry(
                customer=instance, kind=Kind.NOTE, user=user, batch=batch, note=note
            )
        )
    if rows:
        CustomerAuditEntry.objects.bulk_create(rows)
    instance._audit_old = None
