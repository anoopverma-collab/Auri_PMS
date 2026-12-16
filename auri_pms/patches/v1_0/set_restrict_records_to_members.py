"""Store Restrict Records to Project Members as ticked on sites that never saved it."""

import frappe


def execute() -> None:
	"""Write the ticked default once. A site that already saved the setting (ticked or not) is left as it is.

	Without a stored row the setting reads as ticked, but any code that loads PMS Settings and saves it
	would store the missing Check as 0 and open every project's records to everyone by accident."""
	if frappe.db.exists("Singles", {"doctype": "PMS Settings", "field": "restrict_records_to_members"}):
		return
	frappe.db.set_single_value("PMS Settings", "restrict_records_to_members", 1)
