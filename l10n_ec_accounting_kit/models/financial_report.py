import base64
import io

from odoo import _, api, fields, models
from odoo.exceptions import UserError

try:
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter
except ImportError:
    openpyxl = None


# Mapping of account_type to report line categories
ACCOUNT_TYPE_GROUPS = {
    "balance_sheet": {
        "Assets": {
            "Current Assets": [
                "asset_cash",
                "asset_receivable",
                "asset_current",
                "asset_prepayments",
            ],
            "Long-term Assets": [
                "asset_fixed",
                "asset_non_current",
            ],
        },
        "Liabilities": {
            "Current Liabilities": [
                "liability_current",
                "liability_payable",
            ],
            "Long-term Liabilities": [
                "liability_non_current",
            ],
        },
        "Equity": {
            "Owner's Equity": [
                "equity",
                "equity_unaffected",
            ],
        },
    },
    "profit_loss": {
        "Revenue": {
            "Revenue": ["income"],
            "Other Income": ["income_other"],
        },
        "Expenses": {
            "Cost of Goods Sold": ["expense_direct_cost"],
            "Operating Expenses": ["expense"],
            "Depreciation": ["expense_depreciation"],
        },
    },
}


class FinancialReport(models.TransientModel):
    _name = "financial.report"
    _description = "Financial Report"

    # Standard Odoo account type -> (inflow line code, outflow line code)
    CASH_FLOW_TYPE_LINES = {
        'asset_receivable': ('01', '01'),
        'income': ('01', '07'),
        'income_other': ('01', '07'),
        'liability_payable': ('06', '02'),
        'asset_current': ('06', '02'),
        'asset_prepayments': ('06', '02'),
        'expense': ('06', '02'),
        'expense_direct_cost': ('06', '02'),
        'expense_depreciation': ('06', '07'),
        'asset_fixed': ('22', '21'),
        'asset_non_current': ('26', '25'),
        'equity': ('31', '32'),
        'equity_unaffected': ('31', '32'),
        'liability_non_current': ('33', '34'),
        'off_balance': ('06', '07'),
    }

    name = fields.Char(string="Report Name")
    report_type = fields.Selection(
        [
            ("profit_loss", "Profit and Loss Report"),
            ("balance_sheet", "Balance Sheet"),
            ("trial_balance", "Trial Balance"),
            ("general_ledger", "General Ledger"),
            ("aged_receivable", "Aged Receivables"),
            ("aged_payable", "Aged Payables"),
            ("partner_ledger", "Partner Ledger"),
            ("cash_flow", "Cash Flow Statement (Direct Method)"),
        ],
        string="Report Type",
    )
    date_from = fields.Date(string="From Date")
    date_to = fields.Date(string="To Date")
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        default=lambda self: self.env.company,
    )
    line_ids = fields.One2many(
        "financial.report.line", "report_id", string="Details"
    )
    partner_id = fields.Many2one("res.partner", string="Partner")

    def _get_company_id(self):
        return self.company_id.id or self.env.company.id

    def _get_company_code_key(self):
        company = self.company_id or self.env.company
        return str(company.root_id.id)

    def _get_name_lang(self):
        return self.env.lang or 'en_US'

    def generate_profit_loss(self):
        self.ensure_one()
        self.line_ids.unlink()
        company_id = self._get_company_id()
        code_key = self._get_company_code_key()
        lang = self._get_name_lang()
        lines = []
        seq = 0
        section_totals = {}

        # Income accounts
        total_income = 0
        for section, groups in ACCOUNT_TYPE_GROUPS["profit_loss"].items():
            seq += 1
            section_seq = seq
            section_total = 0
            for group_name, account_types in groups.items():
                types_str = ",".join(f"'{t}'" for t in account_types)
                self.env.cr.execute(f"""
                    SELECT aa.id,
                           aa.code_store->>%s AS code,
                           aa.name->>%s AS name_lang,
                           aa.name->>'en_US' AS name_en,
                           COALESCE(SUM(aml.balance), 0) AS balance
                    FROM account_account aa
                    LEFT JOIN account_move_line aml
                        ON aml.account_id = aa.id
                        AND aml.parent_state = 'posted'
                        AND aml.company_id = %s
                        AND aml.date >= %s
                        AND aml.date <= %s
                    WHERE aa.account_type IN ({types_str})
                    GROUP BY aa.id, aa.code_store, aa.name
                    HAVING COALESCE(SUM(aml.balance), 0) != 0
                    ORDER BY aa.code_store->>%s
                """, (code_key, lang, company_id, self.date_from, self.date_to, code_key))
                rows = self.env.cr.fetchall()
                for row in rows:
                    seq += 1
                    balance = row[4]
                    # Income is credit (negative balance), show as positive
                    display = -balance if section == "Revenue" else balance
                    section_total += display
                    lines.append({
                        "report_id": self.id,
                        "sequence": seq,
                        "name": f"{row[1]} {row[2] or row[3]}",
                        "account_code": row[1],
                        "balance": display,
                        "level": 2,
                    })
            if section == "Revenue":
                total_income = section_total
            section_totals[section] = section_total
            lines.append({
                "report_id": self.id,
                "sequence": section_seq,
                "name": f"Total {section}",
                "balance": section_total,
                "level": 1,
                "is_bold": True,
            })

        # Net profit line
        seq += 1
        net_income = (
            section_totals.get("Revenue", 0) - section_totals.get("Expenses", 0)
        )
        lines.append({
            "report_id": self.id,
            "sequence": seq,
            "name": "NET PROFIT/(LOSS)",
            "balance": net_income,
            "level": 0,
            "is_bold": True,
        })

        self.env["financial.report.line"].create(lines)

    def generate_balance_sheet(self):
        self.ensure_one()
        self.line_ids.unlink()
        company_id = self._get_company_id()
        code_key = self._get_company_code_key()
        lang = self._get_name_lang()
        lines = []
        seq = 0

        for section, groups in ACCOUNT_TYPE_GROUPS["balance_sheet"].items():
            seq += 1
            section_seq = seq
            section_total = 0
            for group_name, account_types in groups.items():
                types_str = ",".join(f"'{t}'" for t in account_types)
                self.env.cr.execute(f"""
                    SELECT aa.id,
                           aa.code_store->>%s AS code,
                           aa.name->>%s AS name_lang,
                           aa.name->>'en_US' AS name_en,
                           COALESCE(SUM(aml.balance), 0) AS balance
                    FROM account_account aa
                    LEFT JOIN account_move_line aml
                        ON aml.account_id = aa.id
                        AND aml.parent_state = 'posted'
                        AND aml.company_id = %s
                        AND aml.date <= %s
                    WHERE aa.account_type IN ({types_str})
                    GROUP BY aa.id, aa.code_store, aa.name
                    HAVING COALESCE(SUM(aml.balance), 0) != 0
                    ORDER BY aa.code_store->>%s
                """, (code_key, lang, company_id, self.date_to, code_key))
                rows = self.env.cr.fetchall()
                for row in rows:
                    seq += 1
                    balance = row[4]
                    # Assets: debit = positive; Liabilities/Equity: credit = positive
                    display = balance if section == "Assets" else -balance
                    section_total += display
                    lines.append({
                        "report_id": self.id,
                        "sequence": seq,
                        "name": f"{row[1]} {row[2] or row[3]}",
                        "account_code": row[1],
                        "balance": display,
                        "level": 2,
                    })
            lines.append({
                "report_id": self.id,
                "sequence": section_seq,
                "name": f"TOTAL {section.upper()}",
                "balance": section_total,
                "level": 0,
                "is_bold": True,
            })

        self.env["financial.report.line"].create(lines)

    def generate_trial_balance(self):
        self.ensure_one()
        self.line_ids.unlink()
        company_id = self._get_company_id()
        code_key = self._get_company_code_key()
        lang = self._get_name_lang()

        self.env.cr.execute("""
            SELECT aa.id,
                   aa.code_store->>%s AS code,
                   aa.name->>%s AS name_lang,
                   aa.name->>'en_US' AS name_en,
                   COALESCE(SUM(CASE WHEN aml.date < %s THEN aml.debit ELSE 0 END), 0) AS init_debit,
                   COALESCE(SUM(CASE WHEN aml.date < %s THEN aml.credit ELSE 0 END), 0) AS init_credit,
                   COALESCE(SUM(CASE WHEN aml.date >= %s AND aml.date <= %s THEN aml.debit ELSE 0 END), 0) AS period_debit,
                   COALESCE(SUM(CASE WHEN aml.date >= %s AND aml.date <= %s THEN aml.credit ELSE 0 END), 0) AS period_credit,
                   COALESCE(SUM(CASE WHEN aml.date <= %s THEN aml.debit ELSE 0 END), 0) AS end_debit,
                   COALESCE(SUM(CASE WHEN aml.date <= %s THEN aml.credit ELSE 0 END), 0) AS end_credit
            FROM account_account aa
            LEFT JOIN account_move_line aml
                ON aml.account_id = aa.id
                AND aml.parent_state = 'posted'
                AND aml.company_id = %s
            GROUP BY aa.id, aa.code_store, aa.name
            HAVING COALESCE(SUM(aml.debit), 0) != 0 OR COALESCE(SUM(aml.credit), 0) != 0
            ORDER BY aa.code_store->>%s
        """, (
            code_key, lang,
            self.date_from, self.date_from,
            self.date_from, self.date_to,
            self.date_from, self.date_to,
            self.date_to, self.date_to,
            company_id,
            code_key,
        ))

        lines = []
        totals = [0] * 6
        for seq, row in enumerate(self.env.cr.fetchall(), start=1):
            init_debit, init_credit = row[4], row[5]
            period_debit, period_credit = row[6], row[7]
            end_debit, end_credit = row[8], row[9]
            lines.append({
                "report_id": self.id,
                "sequence": seq,
                "name": f"{row[1]} {row[2] or row[3]}",
                "account_code": row[1],
                "debit": init_debit,
                "credit": init_credit,
                "period_debit": period_debit,
                "period_credit": period_credit,
                "end_debit": end_debit,
                "end_credit": end_credit,
                "level": 2,
            })
            totals[0] += init_debit
            totals[1] += init_credit
            totals[2] += period_debit
            totals[3] += period_credit
            totals[4] += end_debit
            totals[5] += end_credit

        lines.append({
            "report_id": self.id,
            "sequence": len(lines) + 1,
            "name": "TOTAL",
            "debit": totals[0],
            "credit": totals[1],
            "period_debit": totals[2],
            "period_credit": totals[3],
            "end_debit": totals[4],
            "end_credit": totals[5],
            "level": 0,
            "is_bold": True,
        })

        self.env["financial.report.line"].create(lines)

    def generate_general_ledger(self):
        self.ensure_one()
        self.line_ids.unlink()
        company_id = self._get_company_id()
        code_key = self._get_company_code_key()
        lang = self._get_name_lang()

        self.env.cr.execute("""
            SELECT aa.code_store->>%s AS code,
                   aa.name->>%s AS name_lang,
                   aa.name->>'en_US' AS name_en,
                    aml.date,
                    am.name AS move_name,
                    rp.name AS partner,
                    aml.name AS label,
                    aml.debit,
                    aml.credit,
                    aml.balance
            FROM account_move_line aml
            JOIN account_account aa ON aa.id = aml.account_id
            JOIN account_move am ON am.id = aml.move_id
            LEFT JOIN res_partner rp ON rp.id = aml.partner_id
            WHERE aml.parent_state = 'posted'
              AND aml.company_id = %s
              AND aml.date >= %s
              AND aml.date <= %s
            ORDER BY aa.code_store->>%s, aml.date, aml.id
        """, (code_key, lang, company_id, self.date_from, self.date_to, code_key))

        lines = []
        seq = 0
        current_code = None
        for row in self.env.cr.fetchall():
            code = row[0]
            if code != current_code:
                seq += 1
                lines.append({
                    "report_id": self.id,
                    "sequence": seq,
                    "name": f"{code} {row[1] or row[2]}",
                    "account_code": code,
                    "level": 1,
                    "is_bold": True,
                })
                current_code = code
            seq += 1
            lines.append({
                "report_id": self.id,
                "sequence": seq,
                "name": row[6] or row[4] or "",
                "account_code": code,
                "date": row[3],
                "move_name": row[4],
                "partner_name": row[5] or "",
                "debit": row[7],
                "credit": row[8],
                "balance": row[9],
                "level": 3,
            })

        self.env["financial.report.line"].create(lines)

    def generate_aged_report(self, account_type):
        """Generate aged receivable or aged payable report."""
        self.ensure_one()
        self.line_ids.unlink()
        company_id = self._get_company_id()
        date_to = self.date_to

        self.env.cr.execute("""
            SELECT rp.id AS partner_id,
                   rp.name AS partner_name,
                   aml.date_maturity,
                   SUM(aml.amount_residual) AS residual
            FROM account_move_line aml
            JOIN account_account aa ON aa.id = aml.account_id
            JOIN res_partner rp ON rp.id = aml.partner_id
            WHERE aml.parent_state = 'posted'
              AND aa.account_type = %s
              AND aml.company_id = %s
              AND aml.reconciled = false
              AND aml.date <= %s
            GROUP BY rp.id, rp.name, aml.date_maturity
            HAVING SUM(aml.amount_residual) != 0
            ORDER BY rp.name, aml.date_maturity
        """, (account_type, company_id, date_to))

        lines = []
        seq = 0
        current_partner = None
        partner_totals = {}

        for row in self.env.cr.fetchall():
            partner_id, partner_name, date_maturity, residual = row
            if partner_name != current_partner:
                if current_partner and partner_totals:
                    seq += 1
                    lines.append({
                        "report_id": self.id,
                        "sequence": seq,
                        "name": f"Total: {current_partner}",
                        "balance": sum(partner_totals.values()),
                        "debit": partner_totals.get("not_due", 0),
                        "credit": partner_totals.get("0_30", 0),
                        "period_debit": partner_totals.get("31_60", 0),
                        "period_credit": partner_totals.get("61_90", 0),
                        "end_debit": partner_totals.get("91_120", 0),
                        "end_credit": partner_totals.get("over_120", 0),
                        "level": 1,
                        "is_bold": True,
                    })
                current_partner = partner_name
                partner_totals = {}

            # Classify by aging bucket
            if date_maturity and date_maturity > date_to:
                bucket = "not_due"
            elif date_maturity:
                days = (date_to - date_maturity).days
                if days <= 30:
                    bucket = "0_30"
                elif days <= 60:
                    bucket = "31_60"
                elif days <= 90:
                    bucket = "61_90"
                elif days <= 120:
                    bucket = "91_120"
                else:
                    bucket = "over_120"
            else:
                bucket = "over_120"

            partner_totals[bucket] = partner_totals.get(bucket, 0) + residual

        # Last partner total
        if current_partner and partner_totals:
            seq += 1
            lines.append({
                "report_id": self.id,
                "sequence": seq,
                "name": f"Total: {current_partner}",
                "balance": sum(partner_totals.values()),
                "debit": partner_totals.get("not_due", 0),
                "credit": partner_totals.get("0_30", 0),
                "period_debit": partner_totals.get("31_60", 0),
                "period_credit": partner_totals.get("61_90", 0),
                "end_debit": partner_totals.get("91_120", 0),
                "end_credit": partner_totals.get("over_120", 0),
                "level": 1,
                "is_bold": True,
            })

        # Grand total
        if lines:
            seq += 1
            grand = {"not_due": 0, "0_30": 0, "31_60": 0, "61_90": 0, "91_120": 0, "over_120": 0}
            for l in lines:
                if l.get("is_bold"):
                    grand["not_due"] += l.get("debit", 0)
                    grand["0_30"] += l.get("credit", 0)
                    grand["31_60"] += l.get("period_debit", 0)
                    grand["61_90"] += l.get("period_credit", 0)
                    grand["91_120"] += l.get("end_debit", 0)
                    grand["over_120"] += l.get("end_credit", 0)
            lines.append({
                "report_id": self.id,
                "sequence": seq,
                "name": "TOTAL",
                "balance": sum(grand.values()),
                "debit": grand["not_due"],
                "credit": grand["0_30"],
                "period_debit": grand["31_60"],
                "period_credit": grand["61_90"],
                "end_debit": grand["91_120"],
                "end_credit": grand["over_120"],
                "level": 0,
                "is_bold": True,
            })

        self.env["financial.report.line"].create(lines)

    def generate_partner_ledger(self):
        self.ensure_one()
        self.line_ids.unlink()
        company_id = self._get_company_id()
        code_key = self._get_company_code_key()

        partner_filter = ""
        params = [code_key, company_id, self.date_from, self.date_to]
        if self.partner_id:
            partner_filter = "AND aml.partner_id = %s"
            params.append(self.partner_id.id)

        self.env.cr.execute(f"""
            SELECT rp.name AS partner_name,
                   aa.code_store->>%s AS code,
                    aml.date,
                    am.name AS move_name,
                    aml.name AS label,
                    aml.debit,
                    aml.credit,
                    aml.balance,
                    aml.amount_residual
            FROM account_move_line aml
            JOIN account_account aa ON aa.id = aml.account_id
            JOIN account_move am ON am.id = aml.move_id
            JOIN res_partner rp ON rp.id = aml.partner_id
            WHERE aml.parent_state = 'posted'
              AND aml.company_id = %s
              AND aml.date >= %s
              AND aml.date <= %s
              AND aa.account_type IN ('asset_receivable', 'liability_payable')
              {partner_filter}
            ORDER BY rp.name, aml.date, aml.id
        """, params)

        lines = []
        seq = 0
        current_partner = None
        partner_total = 0

        for row in self.env.cr.fetchall():
            partner_name = row[0]
            if partner_name != current_partner:
                if current_partner:
                    seq += 1
                    lines.append({
                        "report_id": self.id,
                        "sequence": seq,
                        "name": f"Total: {current_partner}",
                        "balance": partner_total,
                        "level": 1,
                        "is_bold": True,
                    })
                current_partner = partner_name
                partner_total = 0
                seq += 1
                lines.append({
                    "report_id": self.id,
                    "sequence": seq,
                    "name": partner_name,
                    "level": 0,
                    "is_bold": True,
                })

            seq += 1
            partner_total += row[7]
            lines.append({
                "report_id": self.id,
                "sequence": seq,
                "name": row[4] or row[3] or "",
                "account_code": row[1],
                "date": row[2],
                "move_name": row[3],
                "debit": row[5],
                "credit": row[6],
                "balance": row[7],
                "level": 3,
            })

        if current_partner:
            seq += 1
            lines.append({
                "report_id": self.id,
                "sequence": seq,
                "name": f"Total: {current_partner}",
                "balance": partner_total,
                "level": 1,
                "is_bold": True,
            })

        self.env["financial.report.line"].create(lines)

    # ==================== Cash Flow Statement ====================

    def generate_cash_flow(self):
        """Generate direct-method Cash Flow Statement.

        Works with any chart of accounts: cash detection and counterpart
        classification rely on standard Odoo account types, not codes.
        """
        self.ensure_one()
        self.line_ids.unlink()
        company_id = self._get_company_id()

        # For all posted moves touching liquidity accounts (asset_cash)
        # in the period, get non-cash counterpart lines grouped by
        # account type.
        # net_flow = credit - debit: positive = cash inflow, negative = outflow
        self.env.cr.execute("""
            WITH cash_moves AS (
                SELECT DISTINCT aml.move_id
                FROM account_move_line aml
                JOIN account_account aa ON aa.id = aml.account_id
                WHERE aml.parent_state = 'posted'
                  AND aml.company_id = %s
                  AND aml.date >= %s AND aml.date <= %s
                  AND aa.account_type IN ('asset_cash')
            )
            SELECT aa.account_type AS account_type,
                   SUM(aml.credit - aml.debit) AS net_flow
            FROM account_move_line aml
            JOIN account_account aa ON aa.id = aml.account_id
            JOIN cash_moves cm ON cm.move_id = aml.move_id
            WHERE aml.parent_state = 'posted'
              AND aml.company_id = %s
              AND aml.date >= %s AND aml.date <= %s
              AND aa.account_type NOT IN ('asset_cash')
            GROUP BY aa.account_type
            HAVING SUM(aml.credit - aml.debit) != 0
        """, (company_id, self.date_from, self.date_to,
              company_id, self.date_from, self.date_to))

        # Classify each account type's net flow to a statement line
        flow_by_line = {}
        for account_type, net_flow in self.env.cr.fetchall():
            line_code = self._classify_cash_flow_line(account_type, net_flow)
            flow_by_line[line_code] = flow_by_line.get(line_code, 0) + net_flow

        # Opening cash balance before date_from
        self.env.cr.execute("""
            SELECT COALESCE(SUM(aml.debit - aml.credit), 0)
            FROM account_move_line aml
            JOIN account_account aa ON aa.id = aml.account_id
            WHERE aml.parent_state = 'posted'
              AND aml.company_id = %s
              AND aml.date < %s
              AND aa.account_type IN ('asset_cash')
        """, (company_id, self.date_from))
        opening_cash = self.env.cr.fetchone()[0] or 0

        # Section totals
        op_codes = ['01', '02', '03', '04', '05', '06', '07']
        inv_codes = ['21', '22', '23', '24', '25', '26', '27']
        fin_codes = ['31', '32', '33', '34', '36']
        operating_total = sum(flow_by_line.get(c, 0) for c in op_codes)
        investing_total = sum(flow_by_line.get(c, 0) for c in inv_codes)
        financing_total = sum(flow_by_line.get(c, 0) for c in fin_codes)
        net_change = operating_total + investing_total + financing_total
        closing_cash = opening_cash + net_change

        # Statement structure: (code, name, data_key, is_bold, level)
        STATEMENT_LINES = [
            ("", "I. Cash flows from operating activities", None, True, 0),
            ("01", "Cash receipts from sales of goods, services and other income", "01", False, 1),
            ("02", "Cash payments for suppliers of goods and services", "02", False, 1),
            ("03", "Cash payments for employees", "03", False, 1),
            ("04", "Interest on loans paid", "04", False, 1),
            ("05", "Corporate income tax paid", "05", False, 1),
            ("06", "Other cash receipts from operating activities", "06", False, 1),
            ("07", "Other cash payments for operating activities", "07", False, 1),
            ("20", "Net cash flow from operating activities", "_operating", True, 0),
            ("", "II. Cash flows from investing activities", None, True, 0),
            ("21", "Cash payments for purchase and construction of fixed assets", "21", False, 1),
            ("22", "Cash receipts from disposal of fixed assets", "22", False, 1),
            ("23", "Cash payments for loans and debt instruments", "23", False, 1),
            ("24", "Cash receipts from loans and debt instruments", "24", False, 1),
            ("25", "Cash payments for investments and capital contributions", "25", False, 1),
            ("26", "Cash receipts from investment recoveries", "26", False, 1),
            ("27", "Cash receipts from interest and dividends", "27", False, 1),
            ("30", "Net cash flow from investing activities", "_investing", True, 0),
            ("", "III. Cash flows from financing activities", None, True, 0),
            ("31", "Cash receipts from share issuance and capital contributions", "31", False, 1),
            ("32", "Cash payments for capital repayment and share repurchase", "32", False, 1),
            ("33", "Cash receipts from short-term and long-term loans", "33", False, 1),
            ("34", "Cash payments for loan repayment", "34", False, 1),
            ("36", "Dividends and profits paid to owners", "36", False, 1),
            ("40", "Net cash flow from financing activities", "_financing", True, 0),
            ("50", "Net change in cash (50 = 20+30+40)", "_net", True, 0),
            ("60", "Cash and equivalents at beginning of period", "_opening", False, 0),
            ("70", "Cash and equivalents at end of period (70 = 50+60)", "_closing", True, 0),
        ]

        computed = {
            "_operating": operating_total,
            "_investing": investing_total,
            "_financing": financing_total,
            "_net": net_change,
            "_opening": opening_cash,
            "_closing": closing_cash,
        }

        lines = []
        for seq, (code, name, data_key, is_bold, level) in enumerate(STATEMENT_LINES, start=1):
            amount = 0
            if data_key in computed:
                amount = computed[data_key]
            elif data_key in flow_by_line:
                amount = flow_by_line[data_key]
            lines.append({
                "report_id": self.id,
                "sequence": seq,
                "account_code": code,
                "name": name,
                "balance": amount,
                "level": level,
                "is_bold": is_bold,
            })

        self.env["financial.report.line"].create(lines)

    def _classify_cash_flow_line(self, account_type, net_flow):
        """Classify a counterpart account type's net cash flow to a
        statement line code.

        Uses standard Odoo account types so it works with any chart of
        accounts. net_flow positive = cash inflow, negative = outflow.
        Lines '03' (payroll), '04' (interest), '05' (income tax),
        '27' (dividends received) and '36' (dividends paid) cannot be
        identified from account types alone and stay at zero unless the
        counterpart accounts are typed accordingly.
        """
        inflow_line, outflow_line = self.CASH_FLOW_TYPE_LINES.get(
            account_type or '', ('06', '07'))
        return inflow_line if net_flow > 0 else outflow_line


class FinancialReportLine(models.TransientModel):
    _name = "financial.report.line"
    _description = "Financial Report Line"
    _order = "sequence"

    report_id = fields.Many2one(
        "financial.report", string="Report", ondelete="cascade"
    )
    sequence = fields.Integer()
    name = fields.Char(string="Description")
    account_code = fields.Char(string="Account Code")
    date = fields.Date(string="Date")
    move_name = fields.Char(string="Document Number")
    partner_name = fields.Char(string="Partner")
    debit = fields.Float(string="Debit")
    credit = fields.Float(string="Credit")
    balance = fields.Float(string="Balance")
    period_debit = fields.Float(string="Period Debit")
    period_credit = fields.Float(string="Period Credit")
    end_debit = fields.Float(string="Closing Debit")
    end_credit = fields.Float(string="Closing Credit")
    level = fields.Integer(string="Level", default=2)
    is_bold = fields.Boolean(string="Bold", default=False)

    def action_export_excel(self):
        """Export the current report view to Excel."""
        lines = self._get_lines_to_export('report_id')
        if not lines:
            raise UserError(_("No data to export."))

        report = lines[0].report_id
        excel_data = FinancialReportExcelMixin.generate_excel(report, lines)
        if not excel_data:
            raise UserError(_("Cannot create Excel file. Missing openpyxl library."))

        date_str = report.date_to.strftime("%Y%m%d") if report.date_to else "report"
        filename = f"{report.report_type}_{date_str}.xlsx"

        attachment = self.env["ir.attachment"].create({
            "name": filename,
            "type": "binary",
            "datas": excel_data,
            "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        })
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{attachment.id}?download=true",
            "target": "new",
        }

    def action_export_pdf(self):
        """Export the current report view to PDF."""
        lines = self._get_lines_to_export('report_id')
        if not lines:
            raise UserError(_("No data to export."))

        report = lines[0].report_id
        return self.env.ref(
            "l10n_ec_accounting_kit.action_report_financial_pdf"
        ).report_action(report)

    def _get_lines_to_export(self, parent_field):
        domain = self.env.context.get('active_domain')
        if not domain:
            if not self:
                return self
            domain = [('id', 'in', self.ids)]
        lines = self.search(domain, order='sequence')
        parent_ids = {pid for pid in self.mapped(parent_field).ids if pid}
        if parent_ids:
            lines = lines.filtered(lambda l: l[parent_field].id in parent_ids)
        return lines


class FinancialReportExcelMixin:
    """Mixin providing Excel export for financial reports."""

    # Column definitions per report type
    EXCEL_COLUMNS = {
        "profit_loss": [
            ("account_code", "Account Code", 12),
            ("name", "Description", 45),
            ("balance", "Amount", 18),
        ],
        "balance_sheet": [
            ("account_code", "Account Code", 12),
            ("name", "Description", 45),
            ("balance", "Amount", 18),
        ],
        "trial_balance": [
            ("account_code", "Account Code", 12),
            ("name", "Account Name", 40),
            ("debit", "Opening Debit", 16),
            ("credit", "Opening Credit", 16),
            ("period_debit", "Period Debit", 16),
            ("period_credit", "Period Credit", 16),
            ("end_debit", "Closing Debit", 16),
            ("end_credit", "Closing Credit", 16),
        ],
        "general_ledger": [
            ("date", "Date", 12),
            ("account_code", "Account Code", 12),
            ("move_name", "Doc No.", 16),
            ("partner_name", "Partner", 25),
            ("name", "Description", 40),
            ("debit", "Debit", 16),
            ("credit", "Credit", 16),
            ("balance", "Balance", 16),
        ],
        "aged_receivable": [
            ("name", "Partner", 35),
            ("debit", "Not Due", 16),
            ("credit", "0-30 Days", 16),
            ("period_debit", "31-60 Days", 16),
            ("period_credit", "61-90 Days", 16),
            ("end_debit", "91-120 Days", 16),
            ("end_credit", ">120 Days", 16),
            ("balance", "Total", 16),
        ],
        "aged_payable": [
            ("name", "Partner", 35),
            ("debit", "Not Due", 16),
            ("credit", "0-30 Days", 16),
            ("period_debit", "31-60 Days", 16),
            ("period_credit", "61-90 Days", 16),
            ("end_debit", "91-120 Days", 16),
            ("end_credit", ">120 Days", 16),
            ("balance", "Total", 16),
        ],
        "partner_ledger": [
            ("date", "Date", 12),
            ("account_code", "Account Code", 12),
            ("move_name", "Doc No.", 16),
            ("name", "Description", 40),
            ("debit", "Debit", 16),
            ("credit", "Credit", 16),
            ("balance", "Balance", 16),
        ],
        "cash_flow": [
            ("account_code", "Code", 10),
            ("name", "Line Item", 55),
            ("balance", "Amount", 20),
        ],
    }

    @staticmethod
    def generate_excel(report, lines):
        """Generate Excel file for a financial report and return base64 data."""
        if openpyxl is None:
            return False

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = report.name[:31] if report.name else "Report"

        # Styles
        header_font = Font(bold=True, size=14)
        sub_font = Font(size=11, italic=True)
        col_header_font = Font(bold=True, size=10, color="FFFFFF")
        col_header_fill = PatternFill(start_color="2E86C1", end_color="2E86C1", fill_type="solid")
        bold_font = Font(bold=True, size=10)
        normal_font = Font(size=10)
        num_format = "#,##0"
        thin_border = Border(
            bottom=Side(style="thin", color="CCCCCC"),
        )
        bold_border = Border(
            top=Side(style="thin", color="333333"),
            bottom=Side(style="thin", color="333333"),
        )

        columns = FinancialReportExcelMixin.EXCEL_COLUMNS.get(
            report.report_type, FinancialReportExcelMixin.EXCEL_COLUMNS["profit_loss"]
        )

        # Title row
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(columns))
        title_cell = ws.cell(row=1, column=1, value=report.name or "Report")
        title_cell.font = header_font
        title_cell.alignment = Alignment(horizontal="center")

        # Date range row
        date_str = ""
        if report.date_from and report.date_to:
            date_str = f"From {report.date_from.strftime('%d/%m/%Y')} to {report.date_to.strftime('%d/%m/%Y')}"
        elif report.date_to:
            date_str = f"As of {report.date_to.strftime('%d/%m/%Y')}"
        if date_str:
            ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(columns))
            date_cell = ws.cell(row=2, column=1, value=date_str)
            date_cell.font = sub_font
            date_cell.alignment = Alignment(horizontal="center")

        # Column headers (row 4)
        header_row = 4
        for col_idx, (field, label, width) in enumerate(columns, start=1):
            cell = ws.cell(row=header_row, column=col_idx, value=label)
            cell.font = col_header_font
            cell.fill = col_header_fill
            cell.alignment = Alignment(horizontal="center")
            ws.column_dimensions[get_column_letter(col_idx)].width = width

        # Data rows
        num_fields = {"debit", "credit", "balance", "period_debit", "period_credit",
                       "end_debit", "end_credit"}
        for row_idx, line in enumerate(lines, start=header_row + 1):
            for col_idx, (field, label, width) in enumerate(columns, start=1):
                value = getattr(line, field, None) or ""
                if field == "date" and value:
                    value = value.strftime("%d/%m/%Y")
                elif field in num_fields:
                    value = value if value else 0

                cell = ws.cell(row=row_idx, column=col_idx, value=value)
                cell.font = bold_font if line.is_bold else normal_font
                cell.border = bold_border if line.is_bold else thin_border

                if field in num_fields:
                    cell.number_format = num_format
                    cell.alignment = Alignment(horizontal="right")

        # Freeze header
        ws.freeze_panes = f"A{header_row + 1}"

        output = io.BytesIO()
        wb.save(output)
        return base64.b64encode(output.getvalue())
