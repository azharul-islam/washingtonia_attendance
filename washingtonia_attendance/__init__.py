"""ZKTeco ADMS push-protocol attendance gateway for Frappe/ERPNext.

The app is deliberately split into two halves:

``attendance_ops.wire``
    Pure protocol code. No Frappe imports, no database, no configuration.
    It turns bytes into typed facts and typed intentions into bytes, which is
    why every protocol rule can be unit-tested against recorded payloads.

``attendance_ops`` (ingest, project, identity, reconcile, health)
    The ERPNext side. Events are persisted first and projected afterwards, so
    a device is never told "stored" for something we dropped, and a business
    failure never advances the device's upload cursor.
"""

__version__ = "0.1.0"
