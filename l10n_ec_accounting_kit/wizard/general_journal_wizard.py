from odoo import fields, models


class GeneralJournalWizard(models.TransientModel):
    _name = "general.journal.wizard"
    _description = "General Journal Wizard"

    date_from = fields.Date(
        string="Date From", required=True,
        default=lambda self: fields.Date.today().replace(month=1, day=1),
    )
    date_to = fields.Date(
        string="Date To", required=True,
        default=fields.Date.today,
    )
    journal_ids = fields.Many2many(
        "account.journal", string="Journals",
        help="Leave empty to include all journals",
    )

    def action_generate(self):
        self.ensure_one()
        report = self.env["general.journal"].create({
            "name": "General Journal",
            "date_from": self.date_from,
            "date_to": self.date_to,
            "journal_ids": [(6, 0, self.journal_ids.ids)] if self.journal_ids else False,
        })
        report.generate_lines()

        return {
            "type": "ir.actions.act_window",
            "name": f"General Journal ({self.date_from.strftime('%d/%m/%Y')} - {self.date_to.strftime('%d/%m/%Y')})",
            "res_model": "general.journal.line",
            "view_mode": "list",
            "views": [
                (self.env.ref("l10n_ec_accounting_kit.view_general_journal_line_list").id, "list")
            ],
            "domain": [("journal_report_id", "=", report.id)],
            "context": {"no_breadcrumbs": False},
        }
