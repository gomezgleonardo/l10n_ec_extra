from odoo import api, fields, models


class CashBankBookWizard(models.TransientModel):
    _name = "cash.bank.book.wizard"
    _description = "Cash/Bank Book Wizard"

    book_type = fields.Selection(
        [("cash", "Cash Book"), ("bank", "Bank Book")],
        string="Book Type",
        required=True,
    )
    journal_id = fields.Many2one(
        "account.journal",
        string="Journal",
        help="Leave empty to view all journals of the same type",
    )
    date_from = fields.Date(
        string="From Date",
        required=True,
        default=lambda self: fields.Date.today().replace(month=1, day=1),
    )
    date_to = fields.Date(
        string="To Date",
        required=True,
        default=fields.Date.today,
    )

    @api.onchange("book_type")
    def _onchange_book_type(self):
        if self.book_type:
            return {
                "domain": {
                    "journal_id": [("type", "=", self.book_type)]
                }
            }

    def action_generate(self):
        self.ensure_one()
        name = dict(self._fields["book_type"].selection)[self.book_type]
        book = self.env["cash.bank.book"].create({
            "name": name,
            "book_type": self.book_type,
            "journal_id": self.journal_id.id if self.journal_id else False,
            "date_from": self.date_from,
            "date_to": self.date_to,
        })
        book.generate_lines()

        return {
            "type": "ir.actions.act_window",
            "name": name,
            "res_model": "cash.bank.book.line",
            "view_mode": "list",
            "views": [
                (self.env.ref("l10n_ec_accounting_kit.view_cash_bank_book_line_list").id, "list")
            ],
            "domain": [("book_id", "=", book.id)],
        }
