"""The request decides the table and the acknowledgement shape.

One fact had four sources in the old code: ``table``, ``tablename``, ``type`` and
the first token of each line. A palm query reply on ``?type=BIODATA`` was stored
as ``unhandled table BIODATA``; an empty reply was acked ``BIODATA=0`` and both
units re-sent it every five seconds. These tests pin the envelope contract.
"""

from __future__ import annotations

import unittest

from washingtonia_attendance.attendance_ops import wire


class TestCdataEnvelope(unittest.TestCase):
	def test_tabledata_biodata_echoes_the_name_with_a_count(self):
		env = wire.from_request("cdata", "SN1", {"table": "tabledata", "tablename": "biodata"}, "")
		self.assertIs(env.table, wire.Table.BIODATA)
		self.assertIs(env.form, wire.AckForm.TABLE_COUNT)
		self.assertEqual(wire.upload_ack(env, 2), "biodata=2")

	def test_direct_biodata_post_gets_a_bare_ok(self):
		# The exact form that stopped the five-second palm loop.
		env = wire.from_request("cdata", "SN1", {"table": "BIODATA"}, "BIODATA Pin=2 No=0")
		self.assertIs(env.table, wire.Table.BIODATA)
		self.assertIs(env.form, wire.AckForm.BARE_OK)
		self.assertEqual(wire.upload_ack(env, 1), "OK")

	def test_attlog_and_operlog_use_a_count(self):
		for name in ("ATTLOG", "operlog"):
			env = wire.from_request("cdata", "SN1", {"table": name}, "")
			self.assertIs(env.form, wire.AckForm.OK_COUNT, name)
			self.assertEqual(wire.upload_ack(env, 3), "OK: 3", name)

	def test_rtlog_is_a_bare_ok(self):
		env = wire.from_request("cdata", "SN1", {"table": "rtlog"}, "")
		self.assertIs(env.form, wire.AckForm.BARE_OK)

	def test_unknown_upload_is_a_bare_ok(self):
		env = wire.from_request("cdata", "SN1", {"table": "WEIRDTABLE"}, "one\ntwo\n")
		self.assertIs(env.table, wire.Table.OTHER)
		self.assertIs(env.form, wire.AckForm.BARE_OK)
		self.assertEqual(wire.upload_ack(env, 2), "OK")


class TestQuerydataEnvelope(unittest.TestCase):
	def test_type_is_read_and_biodata_is_case_insensitive(self):
		for token in ("BIODATA", "biodata", "Biodata"):
			env = wire.from_request("querydata", "SN1", {"type": token}, "")
			self.assertIs(env.table, wire.Table.BIODATA, token)
			self.assertEqual(wire.upload_ack(env, 0), "OK", token)

	def test_empty_biodata_reply_still_gets_a_bare_ok(self):
		# The loop class: an empty reply took a different branch and got
		# ``BIODATA=0``, which the unit treats as a failed upload.
		env = wire.from_request("querydata", "SN1", {"type": "BIODATA"}, "")
		self.assertEqual(wire.upload_ack(env, 0), "OK")

	def test_attlog_reply_uses_a_count(self):
		env = wire.from_request("querydata", "SN1", {"type": "attlog"}, "")
		self.assertIs(env.table, wire.Table.ATTLOG)
		self.assertEqual(wire.upload_ack(env, 4), "OK: 4")

	def test_user_reply_echoes_the_table(self):
		env = wire.from_request("querydata", "SN1", {"type": "user"}, "")
		self.assertIs(env.table, wire.Table.USER)
		self.assertEqual(wire.upload_ack(env, 1), "user=1")

	def test_tablename_is_accepted_when_type_is_absent(self):
		env = wire.from_request("querydata", "SN1", {"tablename": "biodata"}, "")
		self.assertIs(env.table, wire.Table.BIODATA)


class TestTypedGrading(unittest.TestCase):
	def test_a_pull_count_is_success(self):
		# ``Pull Palm`` was absent from the old QUERY_KINDS set, so a successful
		# pull's count was graded failed.
		self.assertEqual(wire.grade(wire.Op.QUERY_BIODATA, 2), "acked")

	def test_a_mutating_positive_return_is_failure(self):
		self.assertEqual(wire.grade(wire.Op.UPSERT_USER, 1), "failed")

	def test_unsupported_and_modality_absent_are_facts(self):
		self.assertEqual(wire.grade(wire.Op.UPSERT_USER, -629), "unsupported")
		self.assertEqual(wire.grade(wire.Op.PUT_TEMPLATE, -11), "unsupported")

	def test_destructive_ops_are_typed(self):
		self.assertIn(wire.Op.REBOOT, wire.DESTRUCTIVE_OPS)
		self.assertIn(wire.Op.UNLOCK, wire.DESTRUCTIVE_OPS)
		self.assertNotIn(wire.Op.UPSERT_USER, wire.DESTRUCTIVE_OPS)


if __name__ == "__main__":
	unittest.main()
