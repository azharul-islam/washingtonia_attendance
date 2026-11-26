"""Rate-limited "have I already said this recently?" markers.

Both the unknown-serial path and the ack path can be hit continuously by a
misconfigured terminal. `frappe.log_error` inserts a row every time, so an
unthrottled log is itself a denial-of-service against the Error Log.
"""

from __future__ import annotations

import frappe


def once(key: str, seconds: int = 600) -> bool:
	"""True the first time `key` is seen in the window, False afterwards."""
	cache_key = f"washingtonia_attendance:once:{key}"
	if frappe.cache.get_value(cache_key):
		return False
	frappe.cache.set_value(cache_key, 1, expires_in_sec=seconds)
	return True
