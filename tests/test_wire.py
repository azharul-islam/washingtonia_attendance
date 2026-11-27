"""Protocol regression tests, driven by payloads recorded from the pilot.

Each fixture is a body a real SpeedFace V5L (ZAM230, Ver1.3.7) sent, or a reply
it accepted. Nothing here needs a bench, which is the point: the ack loop, the
name truncation and the `-629` dialect were all found by watching a device.
"""

from __future__ import annotations

import unittest
from datetime import datetime
from pathlib import Path

from washingtonia_attendance.attendance_ops import wire

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> str:
	return (FIXTURES / name).read_text()


class TestAck(unittest.TestCase):
	def test_tabledata_echoes_the_table_the_device_named(self):
		# The exact bug that made the terminal re-send templates every 5 seconds.
		batch = wire.parse_upload("tabledata", fixture("biodata_tabledata.txt"), tablename="biodata")
		self.assertEqual(wire.upload_ack(batch, batch.count), "biodata=1")

	def test_user_table_echoes_user_not_biophoto(self):
		batch = wire.parse_upload("tabledata", fixture("user_tabledata.txt"), tablename="user")
		self.assertEqual(wire.upload_ack(batch, batch.count), "user=1")

	def test_attlog_ack_reports_persisted_rows(self):
		batch = wire.parse_upload("ATTLOG", fixture("attlog_batch.txt"))
		self.assertEqual(batch.count, 3)  # two punches + one unparsed record
		self.assertEqual(wire.upload_ack(batch, 3), "OK: 3")

	def test_rtlog_is_acknowledged_without_a_count(self):
		batch = wire.parse_upload("rtlog", fixture("rtlog_punch.txt"))
		self.assertEqual(wire.upload_ack(batch, batch.count), "OK")

	def test_handshake_block_never_advertises_a_timezone(self):
		# TimeZone= is accepted with Return=0 and ignored; advertising it made a
		# two-hour clock error look like a solved problem.
		body = wire.handshake("ZAM0000000002", wire.HandshakeConfig(attlog_stamp="101"))
		self.assertTrue(body.startswith("GET OPTION FROM: ZAM0000000002\n"))
		self.assertIn("ATTLOGStamp=101", body)
		self.assertNotIn("TimeZone=", body)
		self.assertNotIn("ServerTZ=", body)


class TestPunchParsing(unittest.TestCase):
	def test_realtime_punch_keeps_device_time_and_state(self):
		batch = wire.parse_upload("rtlog", fixture("rtlog_punch.txt"))
		event = batch.events[0]
		self.assertIs(event.kind, wire.Kind.PUNCH)
		self.assertEqual(event.pin, "2")
		self.assertEqual(event.device_time, datetime(2026, 11, 25, 18, 54, 41))
		self.assertEqual(event.state, "OUT")
		self.assertEqual(event.verify, "1")

	def test_access_event_is_not_a_punch(self):
		batch = wire.parse_upload("rtlog", fixture("rtlog_access.txt"))
		self.assertIs(batch.events[0].kind, wire.Kind.ACCESS)

	def test_unknown_inout_is_recorded_as_unknown_not_in(self):
		batch = wire.parse_upload("rtlog", "time=2026-11-25 08:00:00\tpin=7\tevent=3")
		self.assertEqual(batch.events[0].state, "")

	def test_batch_attlog_parses_fields_and_keeps_the_broken_line(self):
		batch = wire.parse_upload("ATTLOG", fixture("attlog_batch.txt"))
		punches = [e for e in batch.events if e.kind is wire.Kind.PUNCH]
		broken = [e for e in batch.events if e.kind is wire.Kind.UNPARSED]
		self.assertEqual(len(punches), 2)
		self.assertEqual(punches[0].state, "IN")
		self.assertEqual(punches[1].state, "OUT")
		self.assertEqual(punches[0].payload["record_id"], 101)
		self.assertEqual(len(broken), 1)


class TestVerifyCodes(unittest.TestCase):
	def test_a_palm_punch_is_palm_not_face(self):
		# Recorded 2026-11-27: a palm punch reported verifytype=25 while the same
		# person's fingerprint reported 1. The template modality for palm is 8, so
		# the punch and template maps are deliberately separate.
		self.assertEqual(wire.Modality.PUNCH_METHODS[25], "Palm")
		self.assertEqual(wire.Modality.PUNCH_METHODS[1], "Fingerprint")


class TestUserParsing(unittest.TestCase):
	def test_device_name_with_a_space_is_preserved(self):
		batch = wire.parse_upload("tabledata", fixture("user_tabledata.txt"), tablename="user")
		event = batch.events[0]
		self.assertEqual(event.pin, "3")
		self.assertEqual(event.payload["name"], "Test User")
		self.assertEqual(event.payload["privilege"], 0)

	def test_lowercase_privilege_is_read(self):
		batch = wire.parse_upload("tabledata", fixture("user_admin.txt"), tablename="user")
		self.assertEqual(batch.events[0].payload["privilege"], 14)

	def test_credentials_are_flagged_as_present(self):
		batch = wire.parse_upload("tabledata", fixture("user_admin.txt"), tablename="user")
		self.assertTrue(batch.events[0].payload["password_present"])
		self.assertTrue(batch.events[0].payload["card_present"])

	def test_space_separated_operlog_keeps_multiword_names(self):
		batch = wire.parse_upload("OPERLOG", fixture("operlog_user.txt"))
		self.assertIs(batch.events[0].kind, wire.Kind.USER)
		self.assertEqual(batch.events[0].pin, "1")
		self.assertEqual(batch.events[0].payload["name"], "Test Enroller")
		self.assertEqual(batch.events[0].payload["privilege"], 14)

	def test_positional_oplog_is_an_access_record_not_unparsed(self):
		# Recorded from ZAM0000000002: a door/menu operation record, not a punch.
		body = "OPLOG 4\t1\t2026-11-26 16:49:34\t1\t0\t0\t0\n"
		batch = wire.parse_upload("OPERLOG", body)
		event = batch.events[0]
		self.assertIs(event.kind, wire.Kind.ACCESS)
		self.assertEqual(str(event.device_time), "2026-11-26 16:49:34")
		self.assertEqual(batch.count, 1)

	def test_resent_identical_record_has_the_same_key(self):
		a = wire.parse_upload("tabledata", fixture("user_tabledata.txt"), tablename="user").events[0]
		b = wire.parse_upload("tabledata", fixture("user_tabledata.txt"), tablename="user").events[0]
		self.assertEqual(a.key, b.key)

	def test_a_rename_is_a_new_record(self):
		a = wire.parse_upload("tabledata", fixture("user_tabledata.txt"), tablename="user").events[0]
		body = fixture("user_tabledata.txt").replace("Test User", "Pilot Renamed")
		b = wire.parse_upload("tabledata", body, tablename="user").events[0]
		self.assertNotEqual(a.key, b.key)


class TestTemplateParsing(unittest.TestCase):
	def test_biodata_keeps_modality_slot_index_hash_and_payload(self):
		# The fixture is ``no=8 index=0``: slot 8, the first template in it. The
		# two positions are independent and both survive.
		batch = wire.parse_upload("tabledata", fixture("biodata_tabledata.txt"), tablename="biodata")
		payload = batch.events[0].payload
		self.assertEqual(payload["modality"], 1)
		self.assertEqual(payload["slot"], 8)
		self.assertEqual(payload["index"], 0)
		self.assertEqual(payload["major"], 10)
		self.assertEqual(payload["size"], 4)
		self.assertEqual(payload["valid"], 1)
		self.assertEqual(payload["duress"], 0)
		self.assertEqual(payload["tmp"], "AAECAw==")
		self.assertEqual(len(payload["sha256"]), 64)

	def test_two_templates_in_one_slot_are_distinct_records(self):
		# Same slot, different template index: a second capture must not dedupe
		# away or overwrite the first.
		a = wire.parse_upload(
			"tabledata", "biodata pin=3\ttype=1\tno=8\tindex=0\ttmp=AAECAw==", tablename="biodata"
		).events[0]
		b = wire.parse_upload(
			"tabledata", "biodata pin=3\ttype=1\tno=8\tindex=1\ttmp=AAECAw==", tablename="biodata"
		).events[0]
		self.assertNotEqual(a.key, b.key)

	def test_re_enrolment_in_the_same_slot_is_a_new_record(self):
		# The raw line is scrubbed (``Tmp=<redacted>``), so identity must use the
		# payload checksum. Before this, a second palm in the same slot looked
		# like a resend and was dropped.
		a = wire.parse_upload(
			"tabledata", "biodata pin=2\ttype=8\tno=0\tindex=0\ttmp=AAECAw==", tablename="biodata"
		).events[0]
		b = wire.parse_upload(
			"tabledata", "biodata pin=2\ttype=8\tno=0\tindex=0\ttmp=AQIDBA==", tablename="biodata"
		).events[0]
		self.assertNotEqual(a.key, b.key)
		c = wire.parse_upload(
			"tabledata", "biodata pin=2\ttype=8\tno=0\tindex=0\ttmp=AAECAw==", tablename="biodata"
		).events[0]
		self.assertEqual(a.key, c.key)

	def test_palm_query_reply_is_parsed(self):
		# Recorded from ZAM0000000001 on 2026-11-26: the answer to
		# ``DATA QUERY BIODATA Type=8 PIN=2`` arrives on querydata with an
		# uppercase table token and a leading ``BIODATA`` word. It was stored as
		# "unhandled table BIODATA" because the gateway read only ``tablename=``.
		line = (
			"BIODATA Pin=2\tNo=0\tIndex=0\tValid=1\tDuress=0\tType=8"
			"\tMajorVer=20\tMinorVer=1\tFormat=0\tTmp=AAECAw=="
		)
		batch = wire.parse_upload("tabledata", line, tablename="BIODATA")
		self.assertIs(batch.table, wire.Table.BIODATA)
		self.assertEqual(batch.count, 1)
		event = batch.events[0]
		self.assertIs(event.kind, wire.Kind.TEMPLATE)
		self.assertEqual(event.pin, "2")
		self.assertEqual(event.payload["modality"], 8)
		self.assertEqual(event.payload["major"], 20)
		self.assertEqual(event.payload["minor"], 1)

	def test_biodata_table_without_tablename_is_parsed(self):
		# Some builds answer ``table=BIODATA`` with no tablename parameter.
		line = "BIODATA Pin=2\tNo=0\tIndex=0\tType=8\tMajorVer=20\tTmp=AAECAw=="
		batch = wire.parse_upload("BIODATA", line)
		self.assertIs(batch.table, wire.Table.BIODATA)
		self.assertEqual(batch.events[0].payload["modality"], 8)
		# A direct ``table=BIODATA`` POST is a query result on cdata; it wants a
		# bare OK. Echoing ``BIODATA=1`` made both units re-send the palm every
		# five seconds.
		self.assertEqual(wire.upload_ack(batch, batch.count), "OK")


class TestCapabilities(unittest.TestCase):
	def test_info_reply_yields_a_profile(self):
		caps = wire.parse_capabilities(fixture("info_reply.txt"))
		profile = wire.profile_from(caps)
		self.assertEqual(profile.firmware, "ZAM230-NF50VA-Ver1.3.7")
		self.assertEqual(profile.platform, "ZAM230_TFT")
		self.assertEqual(profile.max_users, 100)
		self.assertIn(1, profile.modalities)
		self.assertIs(profile.dialect.user(wire.user_hint(profile.firmware, profile.model)), wire.UserVerb.NEW)

	def test_unknown_capabilities_do_not_invent_a_dialect(self):
		profile = wire.profile_from({})
		self.assertIsNone(profile.dialect.user_verb)
		self.assertIs(profile.dialect.user(wire.user_hint(profile.firmware, profile.model)), wire.UserVerb.CLASSIC)
		self.assertEqual(profile.modalities, frozenset())

	def test_mask_adds_palm_even_when_counts_are_present(self):
		# Both terminals report fingerprint/face counts AND the mask
		# ``0:1:0:0:0:0:0:0:1:1:0``. The old fallback-only rule built {1,9}
		# from the counts and then withheld palm as "not reported".
		profile = wire.profile_from(
			{
				"multibiodatasupport": "0:1:0:0:0:0:0:0:1:1:0",
				"maxfingercount": "100",
				"maxfacecount": "100",
			}
		)
		self.assertIn(wire.Modality.PALM, profile.modalities)
		self.assertIn(wire.Modality.FINGERPRINT, profile.modalities)
		self.assertIn(wire.Modality.FACE, profile.modalities)


class TestAcknowledgements(unittest.TestCase):
	def test_multi_line_ack_is_parsed_per_line(self):
		acks = wire.parse_ack(fixture("devicecmd_acks.txt"))
		self.assertEqual([a.return_code for a in acks], [0, 0, -11])
		self.assertEqual({a.command_id for a in acks}, {"1015"})
		self.assertEqual({a.command for a in acks}, {"DATA UPDATE"})

	def test_unsupported_verb_is_distinguishable(self):
		acks = wire.parse_ack(fixture("query_rejected.txt"))
		self.assertEqual(acks[0].return_code, -629)


class TestKv(unittest.TestCase):
	def test_tab_values_keep_interior_spaces(self):
		self.assertEqual(wire.kv("pin=3\tname=Test User"), {"pin": "3", "name": "Test User"})

	def test_space_values_stop_at_the_next_key(self):
		self.assertEqual(
			wire.kv("USER PIN=1 Name=Test Enroller Privilege=14"),
			{"pin": "1", "name": "Test Enroller", "privilege": "14"},
		)

	def test_base64_padding_survives(self):
		self.assertEqual(wire.kv("tmp=AAECAw==")["tmp"], "AAECAw==")

	def test_keys_are_case_insensitive(self):
		self.assertEqual(wire.kv("PIN=1 Privilege=14"), wire.kv("pin=1 privilege=14"))


class TestClock(unittest.TestCase):
	def test_verified_packed_values_round_trip(self):
		# Both values were decoded against the pilot's acknowledgements.
		self.assertEqual(wire.pack(datetime(2026, 11, 25, 12, 59, 31)), "864565171")
		self.assertEqual(wire.unpack("864565171"), datetime(2026, 11, 25, 12, 59, 31))
		self.assertEqual(wire.pack(datetime(2026, 11, 24, 20, 0, 58)), "864504058")
		self.assertEqual(wire.unpack("864504058"), datetime(2026, 11, 24, 20, 0, 58))

	def test_site_time_is_derived_not_offset(self):
		# Same wall clock, different zones: Doha +3, Dubai +4.
		moment = datetime(2026, 11, 25, 19, 0, 0)
		self.assertEqual(
			wire.at_site(moment, device_tz="Asia/Dubai", site_tz="Asia/Qatar"),
			datetime(2026, 11, 25, 18, 0, 0),
		)
		self.assertEqual(
			wire.at_site(moment, device_tz="Asia/Qatar", site_tz="Asia/Qatar"),
			datetime(2026, 11, 25, 19, 0, 0),
		)

	def test_unknown_zone_falls_back_to_the_site_zone(self):
		moment = datetime(2026, 11, 25, 19, 0, 0)
		self.assertEqual(wire.at_site(moment, device_tz="Not/AZone", site_tz="Asia/Qatar"), moment)

	def test_drift_is_positive_when_the_device_is_ahead(self):
		from datetime import UTC

		drift = wire.drift_seconds(
			datetime(2026, 11, 25, 19, 0, 0),
			received_at=datetime(2026, 11, 25, 15, 0, 0, tzinfo=UTC),  # 18:00 Doha
			device_tz="Asia/Qatar",
		)
		self.assertAlmostEqual(drift, 3600, places=3)


class TestRedaction(unittest.TestCase):
	def test_password_value_is_dropped_but_presence_is_kept(self):
		payload = {"name": "Admin", "password": "483920", "password_present": True}
		clean = wire.parse.redact(payload)
		self.assertNotIn("password", clean)
		self.assertTrue(clean["password_present"])
		self.assertEqual(clean["name"], "Admin")

	def test_card_number_survives_because_it_is_not_a_secret(self):
		self.assertEqual(wire.parse.redact({"card": "777"})["card"], "777")


class TestWireLine(unittest.TestCase):
	def test_id_is_prefixed_exactly_once(self):
		self.assertEqual(wire.wire_line("42", "SET OPTIONS DateTime=1"), "C:42:SET OPTIONS DateTime=1")
		self.assertEqual(
			wire.wire_line("7", wire.update_user(wire.DesiredUser("3", "A"), None, wire.TerminalProfile()).lines[0]),
			"C:7:DATA UPDATE USERINFO PIN=3\tName=A",
		)


class TestMultiRecordAck(unittest.TestCase):
	def test_two_user_records_acknowledge_two(self):
		body = fixture("user_tabledata.txt") + fixture("user_admin.txt")
		batch = wire.parse_upload("tabledata", body, tablename="user")
		self.assertEqual(batch.count, 2)
		self.assertEqual(wire.upload_ack(batch, batch.count), "user=2")


class TestFailClosed(unittest.TestCase):
	def test_table_names_are_case_insensitive(self):
		for table in ("attlog", "ATTLOG", "AttLog"):
			batch = wire.parse_upload(table, fixture("attlog_batch.txt"))
			self.assertEqual(batch.table, wire.Table.ATTLOG, table)
			self.assertEqual(len(batch.events), 3, table)

	def test_tabledata_is_case_insensitive(self):
		batch = wire.parse_upload("TableData", fixture("user_tabledata.txt"), tablename="User")
		self.assertEqual(batch.table, wire.Table.USER)
		# The ack echoes the token the terminal named, exact case included.
		self.assertEqual(wire.upload_ack(batch, batch.count), "User=1")

	def test_unknown_table_keeps_its_records_instead_of_dropping_them(self):
		batch = wire.parse_upload("tabledata", "a\nb\n", tablename="fingerprint")
		self.assertEqual(batch.count, 2)
		self.assertTrue(all(event.kind is wire.Kind.UNPARSED for event in batch.events))
		self.assertEqual(wire.upload_ack(batch, batch.count), "fingerprint=2")

	def test_unknown_upload_table_is_stored_as_unparsed(self):
		batch = wire.parse_upload("WEIRDTABLE", "one\ntwo\n")
		self.assertEqual(batch.count, 2)
		# Non-tabledata uploads have no count contract; "OK" is accepted, and the
		# records are held as UNPARSED rather than discarded.
		self.assertEqual(wire.upload_ack(batch, batch.count), "OK")
		self.assertTrue(all(event.kind is wire.Kind.UNPARSED for event in batch.events))

	def test_photo_and_door_state_are_acknowledged_not_stored(self):
		# Deliberate: storing a biometric photo is a privacy problem, and turning
		# door status into `unparsed` events leaves health permanently orange.
		# The terminal still gets a valid ack so it advances its buffer.
		for table, body in (("ATTPHOTO", "photo-bytes"), ("rtstate", "door=open")):
			batch = wire.parse_upload(table, body)
			self.assertEqual(batch.count, 0, table)
			self.assertEqual(wire.upload_ack(batch, 0), "OK", table)

	def test_empty_body_produces_no_events(self):
		self.assertEqual(wire.parse_upload("ATTLOG", "").count, 0)


class TestMixedSeparators(unittest.TestCase):
	def test_tab_then_space_fields_all_parse(self):
		# A ZAM230 realtime record can mix tab-separated and space-separated
		# fields; the old parser lost everything after the first tab.
		data = wire.kv("time=2026-11-25 18:54:41\tpin=2 cardno= event=3 verifytype=1")
		self.assertEqual(data["pin"], "2")
		self.assertEqual(data["time"], "2026-11-25 18:54:41")
		self.assertEqual(data["event"], "3")
		self.assertEqual(data["verifytype"], "1")


class TestScrub(unittest.TestCase):
	def test_password_and_template_values_are_redacted(self):
		raw = "USER PIN=1 Name=Admin Password=483920\tbiodata pin=1 tmp=AAECAw=="
		clean = wire.parse.scrub(raw)
		self.assertNotIn("483920", clean)
		self.assertNotIn("AAECAw==", clean)
		self.assertIn("Password=<redacted>", clean)
		self.assertIn("tmp=<redacted>", clean)
		self.assertIn("PIN=1", clean)

	def test_oversized_raw_is_capped(self):
		clean = wire.parse.scrub("x" * (wire.parse.MAX_RAW + 100))
		self.assertLessEqual(len(clean), wire.parse.MAX_RAW + 20)


class TestTemplateSlot(unittest.TestCase):
	def test_explicit_zero_slot_does_not_hide_the_index(self):
		batch = wire.parse_upload(
			"tabledata",
			"biodata pin=3\ttype=1\tno=0\tindex=8\tvalid=1\ttmp=AAECAw==",
			tablename="biodata",
		)
		self.assertEqual(batch.events[0].payload["index"], 8)


if __name__ == "__main__":
	unittest.main()
