# Washingtonia Attendance

A ZKTeco **ADMS push-protocol** attendance gateway for Frappe / ERPNext / HRMS.
It serves `/iclock` itself — `cdata`, `getrequest`, `devicecmd`, `querydata`,
`registry`, `push`, `rtdata` — so there is no nginx rewrite and no proxy rule.
Terminals push punches, roster rows and biometric templates; the app keeps them
as an append-only event log and projects the punches into HRMS
`Employee Checkin` records.

Built for Frappe v16 (Python 3.14), where `bench` runs the app from the bench's
`apps/` directory like any other custom app.

## Install

```bash
bench get-app https://github.com/azharul-islam/washingtonia_attendance.git
bench --site your.site install-app washingtonia_attendance
bench --site your.site migrate
```

Then, in **Attendance Terminal**, create a row whose serial is the one the
device reports, pick its **Site**, and leave **Sync Users** on. `Disabled` is
the hard stop. Point the terminal's server address at your site; it will poll
`/iclock/getrequest` and push to `/iclock/cdata` by itself.

## Two layers

| Layer | What it does | Testable without a bench? |
|---|---|---|
| `attendance_ops.wire` | bytes ↔ typed facts ↔ command text | yes — stdlib only, fixture-driven |
| `attendance_ops.*` (rest) | ingest, projection, identity, reconciliation, health | on a bench |

The wire layer is pure: it imports no Frappe, opens no database, and turns a
recorded payload into a typed value or an explicit `unparsed` event. Every
protocol rule in it is covered by a fixture under `tests/fixtures/`.

## The five invariants

1. **Persist, then acknowledge.** The device is told the number of records we
   durably hold; business success never reaches the ack. The reverse is also
   true: **an ack is not storage** — a template line for a PIN the terminal does
   not have is accepted and discarded. An ack records a **claim**, not a fact.
   Claims are scoped to a **device generation**, so a wipe or reset invalidates
   them at once, and templates are re-asserted after `template_reassert_days`.
2. **Never write a field we do not own — for a user the terminal has described.**
   ERPNext owns PIN and name; the terminal owns privilege, access group,
   validity, disabled flag, verify mode, keypad password, card, templates and
   clock. For an observed user the command builder cannot express "send the
   default". A PIN the terminal has never reported and never claimed is a
   create; a PIN in the terminal's **Reserved Admin PINs** is never touched.
3. **One mapping.** `Employee.attendance_device_id` is the only writable
   PIN↔employee field. `Terminal User` is a read-only projection of what each
   terminal reported.
4. **Snapshot the dimension.** The event and the check-in carry the site and
   company at the moment of the punch, so moving a terminal does not rewrite
   history.
5. **Derive, don't duplicate.** Presence, reconciliation and fleet uptime are
   queries over the event log, the check-in and the health transitions. Device
   state is derived too: `state.load()` reads observations and
   current-generation claims, so there is no writable roster mirror.

The protocol model is deliberately typed: an `Envelope` owns table identity, a
`Dialect` owns wire spelling on independent axes, an `Op` owns command identity,
and `DeviceState` owns what the device is believed to hold.

## Reports

Five read-only Script Reports, site-scoped by the same User Permission as the
API:

| Report | Answers |
|---|---|
| Attendance Reconciliation | per terminal/day: received, applied, held, unparsed, check-ins, delta |
| Fleet Health | status, last contact, drift, pending/held, uptime over a window |
| Attendance Exceptions | the daily work queue: held, unparsed, clock suspect, missing consent |
| Site Presence | per site: punched in vs assumed in, with the window and rule stated |
| Leavers Still Enrolled | employees who left and still carry a PIN |

## Tests

The wire layer needs Python 3.11+ (`StrEnum`); the app as a whole targets
Frappe v16, which runs on 3.14.

```bash
PYTHONPATH=. python -m unittest discover -s tests
```

The fixtures under `tests/fixtures/` are payload shapes recorded from real
terminals (SpeedFace V5L, ZAM230, firmware Ver1.3.7), with identifying values
replaced. Add a fixture before fixing a wire bug; the corpus is the protocol
contract.

## Not in this app

Corrections (use HRMS `Attendance Request`), attendance computation (HRMS Shift
Type auto-attendance), door/access rules, photos, geofencing, payroll.

## License

MIT — see [LICENSE](LICENSE).
