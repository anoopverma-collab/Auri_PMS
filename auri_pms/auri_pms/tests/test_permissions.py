"""Visibility rules (T-110 .. T-119)."""

import json

import frappe
from frappe.desk.query_report import run as run_report
from frappe.desk.search import search_link

from auri_pms import permissions
from auri_pms.auri_pms.api import time_project_query
from auri_pms.auri_pms.tests.utils import (
	DEV,
	MGR,
	OUT,
	REP,
	TM,
	TrackerTestCase,
	days_ago,
	ensure_company,
)
from auri_pms.auri_pms.utils import can_create_doctype, portfolio_projects, projects_with_capability
from auri_pms.permissions import can_see_project, can_see_project_records


class TestPermissions(TrackerTestCase):
	def setUp(self):
		super().setUp()
		self.alp_item = self.new_item(MGR, subject="Alpha secret")
		self.bet_item = self.new_item(MGR, self.BET, subject="Beta public")

	def names(self, user, doctype="Work Item"):
		with self.as_user(user):
			return set(frappe.get_list(doctype, pluck="name", limit_page_length=0))

	def created(self, *items):
		return {i.name for i in items}

	def test_t110_outsider_sees_only_public(self):
		"""T-110: out only sees BET items, read-only (checked on the items this test created, so other data may exist)."""
		visible = self.names(OUT)
		self.assertIn(self.bet_item.name, visible)
		self.assertNotIn(self.alp_item.name, visible)
		self.assertFalse(frappe.has_permission("Work Item", "write", doc=self.bet_item.name, user=OUT))

	def test_t111_member_sees_alp_and_bet(self):
		"""T-111: dev sees ALP (member) and BET (public, read-only) items."""
		self.assertTrue(self.created(self.alp_item, self.bet_item) <= self.names(DEV))

	def test_t112_manager_sees_all(self):
		"""T-112: tm sees everything."""
		self.assertTrue(self.created(self.alp_item, self.bet_item) <= self.names(TM))
		self.assertEqual(self.names(TM), set(frappe.get_all("Work Item", pluck="name")))

	def test_t113_outsider_cannot_open_private_item(self):
		"""T-113: has_permission is False and opening the document raises PermissionError."""
		self.assertFalse(frappe.has_permission("Work Item", "read", doc=self.alp_item.name, user=OUT))
		with self.as_user(OUT):
			self.assertRaises(
				frappe.PermissionError,
				frappe.get_doc("Work Item", self.alp_item.name).check_permission,
				"read",
			)

	def test_t114_link_search_respects_visibility(self):
		"""T-114: search_link as out returns no ALP items."""
		with self.as_user(OUT):
			values = {r["value"] for r in search_link("Work Item", "")}
		self.assertIn(self.bet_item.name, values)
		self.assertNotIn(self.alp_item.name, values)

	def test_t115_time_entries_and_releases(self):
		"""T-115: get_list on Time Entry and Release as out returns only BET records."""
		self.logged_time(MGR, None, 1, project=self.ALP)
		bet_entry = self.logged_time(MGR, None, 1, project=self.BET)
		bet_release = frappe.get_doc(
			{"doctype": "Release", "release_name": "b1", "project": self.BET}
		).insert()
		time_entries, releases = self.names(OUT, "Time Entry"), self.names(OUT, "Release")
		self.assertIn(bet_entry.name, time_entries)
		self.assertIn(bet_release.name, releases)
		self.assertFalse(
			frappe.get_all("Time Entry", {"name": ["in", list(time_entries)], "project": self.ALP})
		)
		self.assertFalse(frappe.get_all("Release", {"name": ["in", list(releases)], "project": self.ALP}))

	def test_t116_parent_membership_does_not_grant_child_access(self):
		"""T-116: membership of a parent project gives no access to its child project."""
		parent = frappe.get_doc(
			{
				"doctype": "Project",
				"company": ensure_company(),
				"project_name": "Parent",
				"pms_enabled": 1,
				"tracker_identifier": "PAR",
				"tracker_members": [
					{"user": OUT, "project_role": "Developer"},
					{"user": MGR, "project_role": "Manager"},
				],
			}
		).insert()
		child = frappe.get_doc(
			{
				"doctype": "Project",
				"company": ensure_company(),
				"project_name": "Child",
				"pms_enabled": 1,
				"tracker_identifier": "CHD",
				"parent_project": parent.name,
				"tracker_members": [{"user": MGR, "project_role": "Manager"}],
			}
		).insert()
		child_item = self.new_item(MGR, child.name)
		self.assertNotIn(child_item.name, self.names(OUT))

	def test_t117_disabled_user_loses_access(self):
		"""T-117: after disabling dev, get_list returns nothing."""
		self.assertIn(self.alp_item.name, self.names(DEV))
		frappe.db.set_value("User", DEV, "enabled", 0)
		from auri_pms.auri_pms.utils import clear_cache

		clear_cache()
		self.assertEqual(self.names(DEV), set())

	def test_t118_deleting_items(self):
		"""T-118: rep, items with time or children are refused; a clean item is deleted and its ToDos closed."""
		own = self.new_item(REP)
		with self.as_user(REP):
			self.assertRaises(frappe.ValidationError, frappe.delete_doc, "Work Item", own.name)
		with_time = self.new_item(MGR)
		self.logged_time(DEV, with_time.name, 1)
		parent = self.new_item(MGR)
		self.new_item(MGR, parent_work_item=parent.name)
		clean = self.new_item(MGR, assigned_to=DEV)
		with self.as_user(MGR):
			self.assertRaises(frappe.ValidationError, frappe.delete_doc, "Work Item", with_time.name)
			self.assertRaises(frappe.ValidationError, frappe.delete_doc, "Work Item", parent.name)
			frappe.delete_doc("Work Item", clean.name)
		self.assertFalse(frappe.db.exists("Work Item", clean.name))
		self.assertFalse(frappe.db.exists("ToDo", {"reference_name": clean.name, "status": "Open"}))

	def test_t119_reports_respect_visibility(self):
		"""T-119: no script report shows ALP data to out."""
		self.new_item(MGR, due_date=days_ago(3), subject="Alpha overdue", release=self.world.releases["v1"])
		self.logged_time(MGR, None, 2, project=self.ALP)
		filters = {
			"Work Item Summary": {},
			"Time Log Summary": {"from_date": days_ago(7), "to_date": days_ago(-1), "group_by": "Project"},
			"Release Progress": {},
			"Overdue Work Items": {},
		}
		for report, report_filters in filters.items():
			with self.as_user(TM):
				visible = json.dumps(run_report(report, report_filters)["result"], default=str)
			self.assertIn(self.ALP, visible, f"{report} should show ALP to a manager")
			with self.as_user(OUT):
				hidden = json.dumps(run_report(report, report_filters)["result"], default=str)
			self.assertNotIn(self.ALP, hidden, report)


class TestAllocationOnly(TrackerTestCase):
	"""Only the people allocated to a project change its data; an Auri PMS Admin or System Manager may change any."""

	def test_a_non_member_cannot_change_a_work_item_of_a_public_project(self):
		item = self.new_item(MGR, self.BET)
		for ptype in ("write", "delete"):
			self.assertFalse(frappe.has_permission("Work Item", ptype, doc=item.name, user=OUT))
			self.assertFalse(frappe.has_permission("Work Item", ptype, doc=item.name, user=DEV))

	def test_a_member_can_change_the_work_items_of_their_project(self):
		item = self.new_item(MGR)
		self.assertTrue(frappe.has_permission("Work Item", "write", doc=item.name, user=MGR))

	def test_an_admin_can_change_any_project(self):
		item = self.new_item(MGR, self.BET)
		self.assertTrue(frappe.has_permission("Work Item", "write", doc=item.name, user=TM))

	def test_a_non_member_cannot_edit_the_project_itself(self):
		self.assertFalse(frappe.has_permission("Project", "write", doc=self.BET, user=OUT))
		self.assertFalse(frappe.has_permission("Project", "write", doc=self.BET, user=DEV))
		self.assertTrue(frappe.has_permission("Project", "write", doc=self.ALP, user=MGR))


class TestMembersSeeOnlyOwnWorkItems(TrackerTestCase):
	"""Project Role > Can See All Work Items: unticked, a member sees only the items assigned to them."""

	def setUp(self):
		super().setUp()
		self.mine = self.new_item(MGR, subject="Assigned to dev", assigned_to=DEV)
		self.extra = self.new_item(
			MGR, subject="Dev is an extra assignee", additional_assignees=[{"user": DEV}]
		)
		self.others = self.new_item(MGR, subject="Assigned to the manager", assigned_to=MGR)
		self.nobody = self.new_item(MGR, subject="Unassigned")
		self.raised = self.new_item(DEV, subject="Raised by dev", assigned_to=MGR)

	def names(self, user):
		with self.as_user(user):
			return set(frappe.get_list("Work Item", pluck="name", limit_page_length=0))

	def created(self):
		return {i.name for i in (self.mine, self.extra, self.others, self.nobody, self.raised)}

	def test_ticked_a_member_sees_every_item_of_their_project(self):
		self.assertTrue(frappe.get_meta("Project Role").get_field("can_see_all_items"))
		self.assertTrue(self.created() <= self.names(DEV))  # the shipped Developer role has it ticked

	def test_the_box_is_per_role_so_a_reporter_sees_only_their_own(self):
		self.assertTrue(self.created() <= self.names(DEV))
		self.assertEqual(self.names(REP) & self.created(), set())  # the shipped Reporter role has it unticked

	def test_unticked_a_member_sees_only_the_items_assigned_to_or_raised_by_them(self):
		self.set_see_all(False)
		seen = self.names(DEV) & self.created()
		self.assertEqual(seen, {self.mine.name, self.extra.name, self.raised.name})

	def test_unticked_a_member_cannot_open_an_item_assigned_to_someone_else(self):
		self.set_see_all(False)
		self.assertTrue(frappe.has_permission("Work Item", "read", doc=self.mine.name, user=DEV))
		self.assertTrue(frappe.has_permission("Work Item", "write", doc=self.extra.name, user=DEV))
		self.assertFalse(frappe.has_permission("Work Item", "read", doc=self.others.name, user=DEV))
		self.assertFalse(frappe.has_permission("Work Item", "read", doc=self.nobody.name, user=DEV))
		self.assertTrue(frappe.has_permission("Work Item", "read", doc=self.raised.name, user=DEV))

	def test_unticked_a_manager_and_an_admin_still_see_everything(self):
		self.set_see_all(False)
		self.assertTrue(self.created() <= self.names(MGR))  # Manager role: can see all
		self.assertTrue(self.created() <= self.names(TM))  # Auri PMS Admin

	def test_unticked_a_public_project_stays_readable_for_a_non_member(self):
		self.set_see_all(False)
		item = self.new_item(MGR, self.BET, subject="Public ticket")
		self.assertIn(item.name, self.names(OUT))

	def test_unticked_a_member_can_still_create_an_item(self):
		self.set_see_all(False)
		item = self.new_item(DEV, subject="Raised for the manager", assigned_to=MGR)
		self.assertEqual(item.author, DEV)
		self.assertIn(item.name, self.names(DEV))  # the member who raised it still sees it
		self.assertNotIn(item.name, self.names(REP))


class TestRoleBoxIsPerProject(TrackerTestCase):
	def test_the_same_person_can_see_all_on_one_project_and_only_their_own_on_another(self):
		"""Developer on Alpha and Reporter on Beta: the box of each role decides, project by project."""
		bet = frappe.get_doc("Project", self.BET)
		bet.append("tracker_members", {"user": DEV, "project_role": "Reporter"})
		bet.save(ignore_permissions=True)
		on_alpha = self.new_item(MGR, subject="Alpha item")
		on_beta = self.new_item(MGR, self.BET, subject="Beta item")
		with self.as_user(DEV):
			seen = set(frappe.get_list("Work Item", pluck="name", limit_page_length=0))
		self.assertIn(on_alpha.name, seen)  # Developer role: sees all
		self.assertNotIn(on_beta.name, seen)  # Reporter role on Beta: only their own


class TestRestrictRecordsToMembers(TrackerTestCase):
	"""PMS Settings > Restrict Records to Project Members: the membership check on a project's records."""

	def setUp(self):
		super().setUp()
		self.private = self.new_item(MGR, subject="Alpha private")
		self.addCleanup(self.set_restrict, 1)  # the real default: ticked

	def set_restrict(self, value: int) -> None:
		frappe.db.set_single_value("PMS Settings", "restrict_records_to_members", value)

	def names(self, user):
		with self.as_user(user):
			return set(frappe.get_list("Work Item", pluck="name", limit_page_length=0))

	def test_ticked_a_non_member_cannot_see_a_private_project(self):
		self.set_restrict(1)
		self.assertNotIn(self.private.name, self.names(OUT))
		self.assertFalse(frappe.has_permission("Work Item", "read", doc=self.private.name, user=OUT))

	def test_a_site_that_never_saved_it_restricts(self):
		frappe.db.delete("Singles", {"doctype": "PMS Settings", "field": "restrict_records_to_members"})
		self.assertNotIn(self.private.name, self.names(OUT))

	def test_unticked_a_non_member_sees_the_private_project(self):
		self.set_restrict(0)
		self.assertIn(self.private.name, self.names(OUT))
		self.assertTrue(frappe.has_permission("Work Item", "read", doc=self.private.name, user=OUT))

	def test_unticked_a_non_member_still_cannot_change_it(self):
		self.set_restrict(0)
		self.assertFalse(frappe.has_permission("Work Item", "write", doc=self.private.name, user=OUT))

	def test_ticked_the_dashboards_list_only_member_projects(self):
		self.set_restrict(1)
		with self.as_user(OUT):
			self.assertNotIn(self.ALP, portfolio_projects())

	def test_unticked_the_dashboards_list_every_project(self):
		self.set_restrict(0)
		with self.as_user(OUT):
			self.assertIn(self.ALP, portfolio_projects())

	def test_unticked_a_non_member_still_has_no_health_cost_tab(self):
		self.set_restrict(0)
		with self.as_user(OUT):
			self.assertEqual(projects_with_capability("can_see_health_cost"), [])

	def test_ticked_a_non_member_cannot_open_the_project_figures(self):
		self.set_restrict(1)
		with self.as_user(OUT):
			self.assertFalse(can_see_project_records(self.ALP))


class TestValidateProjectAccess(TrackerTestCase):
	"""PMS Settings > Validate Project Access: the membership check on the Project record only."""

	def setUp(self):
		super().setUp()
		self.private = self.new_item(MGR, subject="Alpha private")
		self.addCleanup(self.set_validate, 1)  # the real default: ticked
		self.addCleanup(self.set_restrict, 1)

	def set_validate(self, value: int) -> None:
		frappe.db.set_single_value("PMS Settings", "validate_project_access", value)

	def set_restrict(self, value: int) -> None:
		frappe.db.set_single_value("PMS Settings", "restrict_records_to_members", value)

	def test_ticked_a_non_member_cannot_see_a_private_project(self):
		self.set_validate(1)
		self.assertFalse(frappe.has_permission("Project", "read", doc=self.ALP, user=OUT))
		self.assertFalse(can_see_project(self.ALP, OUT))

	def test_a_site_that_never_saved_it_validates(self):
		frappe.db.delete("Singles", {"doctype": "PMS Settings", "field": "validate_project_access"})
		self.assertFalse(can_see_project(self.ALP, OUT))

	def test_unticked_a_non_member_sees_the_project(self):
		self.set_validate(0)
		self.assertTrue(can_see_project(self.ALP, OUT))

	def test_unticked_the_records_stay_hidden_while_they_are_restricted(self):
		self.set_validate(0)
		self.set_restrict(1)
		with self.as_user(OUT):
			names = set(frappe.get_list("Work Item", pluck="name", limit_page_length=0))
			self.assertNotIn(self.private.name, names)
			self.assertFalse(can_see_project_records(self.ALP))
			self.assertNotIn(self.ALP, portfolio_projects())
		self.assertFalse(frappe.has_permission("Work Item", "read", doc=self.private.name, user=OUT))

	def test_unticked_every_record_keeps_its_membership_filter(self):
		self.set_validate(0)
		self.set_restrict(1)
		for query in (
			permissions.work_item_query,
			permissions.time_entry_query,
			permissions.release_query,
			permissions.sprint_query,
			permissions.risk_register_query,
			permissions.status_report_query,
			permissions.snapshot_query,
		):
			self.assertIn("tabProject Member", query(OUT), query.__name__)
		self.assertEqual(permissions.project_query(OUT), "")  # the Project record itself is open


class TestAllowTimeWithoutAllocation(TrackerTestCase):
	"""PMS Settings > Allow Time Logging Without Allocation: a non-member may log their own time."""

	def setUp(self):
		super().setUp()
		self.item = self.new_item(MGR, subject="Alpha work")
		frappe.db.set_single_value(
			"PMS Settings", "restrict_records_to_members", 0
		)  # OUT can see the project
		self.addCleanup(frappe.db.set_single_value, "PMS Settings", "restrict_records_to_members", 1)
		self.addCleanup(self.set_allow, 0)  # the real default: unticked

	def set_allow(self, value: int) -> None:
		frappe.db.set_single_value("PMS Settings", "allow_time_without_allocation", value)
		frappe.clear_document_cache("PMS Settings", "PMS Settings")

	def test_unticked_a_non_member_cannot_log_time(self):
		self.set_allow(0)
		self.assertThrows(
			"not allowed to log time", lambda: self.logged_time(OUT, self.item.name), frappe.ValidationError
		)

	def test_a_site_that_never_saved_it_stays_closed(self):
		frappe.db.delete("Singles", {"doctype": "PMS Settings", "field": "allow_time_without_allocation"})
		frappe.clear_document_cache("PMS Settings", "PMS Settings")
		self.assertThrows(
			"not allowed to log time", lambda: self.logged_time(OUT, self.item.name), frappe.ValidationError
		)

	def test_ticked_a_non_member_logs_time(self):
		self.set_allow(1)
		entry = self.logged_time(OUT, self.item.name)
		self.assertEqual(entry.user, OUT)
		self.assertEqual(entry.project, self.ALP)

	def test_ticked_a_non_member_may_change_their_own_entry(self):
		self.set_allow(1)
		entry = self.logged_time(OUT, self.item.name)
		self.assertTrue(frappe.has_permission("Time Entry", "write", doc=entry.name, user=OUT))
		self.save_as(OUT, entry, hours=2)
		self.assertEqual(frappe.db.get_value("Time Entry", entry.name, "hours"), 2)

	def test_ticked_a_non_member_cannot_change_another_users_entry(self):
		self.set_allow(1)
		entry = self.logged_time(MGR, self.item.name)
		self.assertFalse(frappe.has_permission("Time Entry", "write", doc=entry.name, user=OUT))

	def test_ticked_a_non_member_cannot_log_for_someone_else(self):
		self.set_allow(1)
		self.assertThrows(
			"only change your own",
			lambda: self.logged_time(OUT, self.item.name, entry_user=MGR),
			frappe.ValidationError,
		)

	def test_ticked_a_non_member_still_cannot_change_the_work_item(self):
		self.set_allow(1)
		self.assertFalse(frappe.has_permission("Work Item", "write", doc=self.item.name, user=OUT))

	def test_ticked_the_new_button_is_offered(self):
		self.set_allow(1)
		with self.as_user(OUT):
			self.assertTrue(can_create_doctype("Time Entry"))


class TestTimeOnAnyProject(TrackerTestCase):
	"""Allow Time Logging Without Allocation opens time entries only: the project's other records stay restricted."""

	def setUp(self):
		super().setUp()
		self.item = self.new_item(MGR, subject="Alpha work")
		frappe.db.set_single_value("PMS Settings", "restrict_records_to_members", 1)
		self.addCleanup(self.set_allow, 0)  # the real default: unticked
		self.set_allow(1)

	def set_allow(self, value: int) -> None:
		frappe.db.set_single_value("PMS Settings", "allow_time_without_allocation", value)
		frappe.clear_document_cache("PMS Settings", "PMS Settings")

	def test_a_non_member_logs_time_on_a_project_they_cannot_see(self):
		entry = self.logged_time(OUT, project=self.ALP)
		self.assertEqual((entry.user, entry.project), (OUT, self.ALP))

	def test_the_non_member_sees_and_changes_their_own_entry(self):
		entry = self.logged_time(OUT, project=self.ALP)
		with self.as_user(OUT):
			self.assertIn(entry.name, frappe.get_list("Time Entry", pluck="name", limit_page_length=0))
		self.assertTrue(frappe.has_permission("Time Entry", "read", doc=entry.name, user=OUT))
		self.save_as(OUT, entry, hours=2)
		with self.as_user(OUT):
			frappe.delete_doc("Time Entry", entry.name)
		self.assertFalse(frappe.db.exists("Time Entry", entry.name))

	def test_the_non_member_does_not_see_other_peoples_time(self):
		theirs = self.logged_time(MGR, self.item.name)
		with self.as_user(OUT):
			self.assertNotIn(theirs.name, frappe.get_list("Time Entry", pluck="name", limit_page_length=0))
		self.assertFalse(frappe.has_permission("Time Entry", "read", doc=theirs.name, user=OUT))

	def test_the_other_records_stay_hidden(self):
		self.logged_time(OUT, project=self.ALP)
		with self.as_user(OUT):
			self.assertNotIn(self.item.name, frappe.get_list("Work Item", pluck="name", limit_page_length=0))
		self.assertFalse(frappe.has_permission("Work Item", "read", doc=self.item.name, user=OUT))

	def test_the_time_project_picker_lists_every_project(self):
		with self.as_user(OUT):
			rows = time_project_query("Project", "", "name", 0, 100, None)
		self.assertIn(self.ALP, [r[0] for r in rows])

	def test_unticked_the_picker_and_the_check_are_back_to_members(self):
		self.set_allow(0)
		with self.as_user(OUT):
			self.assertNotIn(
				self.ALP, [r[0] for r in time_project_query("Project", "", "name", 0, 100, None)]
			)
		self.assertThrows(
			"not allowed to log time", lambda: self.logged_time(OUT, project=self.ALP), frappe.ValidationError
		)
