from odoo import api, fields, models


class VnFinancialReportWizard(models.TransientModel):
    _name = "financial.report.wizard"
    _description = "Financial Report Wizard"

    report_type = fields.Selection(
        [
            ("profit_loss", "Profit & Loss"),
            ("balance_sheet", "Balance Sheet"),
            ("trial_balance", "Trial Balance"),
            ("general_ledger", "General Ledger"),
            ("aged_receivable", "Aged Receivable"),
            ("aged_payable", "Aged Payable"),
            ("partner_ledger", "Partner Ledger"),
            ("cash_flow", "Cash Flow Statement"),
        ],
        string="Report Type",
        required=True,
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
    partner_id = fields.Many2one(
        "res.partner",
        string="Partner",
        help="Filter by partner (only used for Partner Ledger)",
    )

    def _create_and_generate_report(self):
        """Create report record, generate lines, return (report, lines)."""
        self.ensure_one()
        report = self.env["financial.report"].create({
            "name": dict(self._fields["report_type"].selection)[self.report_type],
            "report_type": self.report_type,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "partner_id": self.partner_id.id if self.partner_id else False,
        })

        generators = {
            "profit_loss": report.generate_profit_loss,
            "balance_sheet": report.generate_balance_sheet,
            "trial_balance": report.generate_trial_balance,
            "general_ledger": report.generate_general_ledger,
            "aged_receivable": lambda: report.generate_aged_report("asset_receivable"),
            "aged_payable": lambda: report.generate_aged_report("liability_payable"),
            "partner_ledger": report.generate_partner_ledger,
            "cash_flow": report.generate_cash_flow,
        }
        generators[self.report_type]()
        return report

    def action_generate(self):
        self.ensure_one()
        report = self._create_and_generate_report()

        # Determine view
        view_map = {
            "trial_balance": "l10n_ec_accounting_kit.view_financial_report_trial_balance",
            "general_ledger": "l10n_ec_accounting_kit.view_financial_report_general_ledger",
            "partner_ledger": "l10n_ec_accounting_kit.view_financial_report_partner_ledger",
            "aged_receivable": "l10n_ec_accounting_kit.view_financial_report_aged",
            "aged_payable": "l10n_ec_accounting_kit.view_financial_report_aged",
            "cash_flow": "l10n_ec_accounting_kit.view_financial_report_cash_flow",
        }
        tree_view = view_map.get(self.report_type, "l10n_ec_accounting_kit.view_financial_report_pl_bs")

        return {
            "type": "ir.actions.act_window",
            "name": report.name,
            "res_model": "financial.report.line",
            "view_mode": "list",
            "views": [(self.env.ref(tree_view).id, "list")],
            "domain": [("report_id", "=", report.id)],
            "context": {"no_breadcrumbs": False},
        }
