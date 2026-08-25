from odoo import _, api, fields, models
from odoo.exceptions import UserError

import base64
import io

try:
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter
except ImportError:
    openpyxl = None


class CashBankBook(models.TransientModel):
    _name = "cash.bank.book"
    _description = "Cash Fund Register / Bank Book"

    name = fields.Char(string="Report Name")
    book_type = fields.Selection(
        [("cash", "Cash Fund Register"), ("bank", "Bank Deposit Register")],
        string="Book Type",
        required=True,
    )
    journal_id = fields.Many2one("account.journal", string="Journal")
    date_from = fields.Date(string="From Date", required=True)
    date_to = fields.Date(string="To Date", required=True)
    company_id = fields.Many2one(
        "res.company", default=lambda self: self.env.company
    )
    line_ids = fields.One2many(
        "cash.bank.book.line", "book_id", string="Details"
    )

    def generate_lines(self):
        """Generate cash/bank book lines from journal items."""
        self.ensure_one()
        self.line_ids.unlink()

        # Liquidity accounts (asset_cash covers both cash and bank journals)
        account_types = ("asset_cash",)

        # Build journal filter
        journal_clause = ""
        params = [
            self.company_id.id,
            tuple(account_types),
            self.date_from,
            self.date_to,
        ]
        if self.journal_id:
            journal_clause = "AND aml.journal_id = %s"
            params.append(self.journal_id.id)
        else:
            # Filter by journal type
            jtype = "cash" if self.book_type == "cash" else "bank"
            journal_clause = "AND aj.type = %s"
            params.append(jtype)

        # Get opening balance
        self.env.cr.execute(f"""
            SELECT COALESCE(SUM(aml.debit - aml.credit), 0)
            FROM account_move_line aml
            JOIN account_move am ON am.id = aml.move_id
            JOIN account_account aa ON aa.id = aml.account_id
            JOIN account_journal aj ON aj.id = aml.journal_id
            WHERE am.state = 'posted'
              AND aml.company_id = %s
              AND aa.account_type IN %s
              AND aml.date < %s
              {journal_clause}
        """, [
            self.company_id.id,
            tuple(account_types),
            self.date_from,
        ] + ([self.journal_id.id] if self.journal_id else [
            "cash" if self.book_type == "cash" else "bank"
        ]))
        opening_balance = self.env.cr.fetchone()[0] or 0

        # Get transactions in period
        self.env.cr.execute(f"""
            SELECT
                aml.date,
                am.name AS move_name,
                COALESCE(aml.name, '') AS description,
                COALESCE(rp.name, '') AS partner_name,
                aml.debit,
                aml.credit
            FROM account_move_line aml
            JOIN account_move am ON am.id = aml.move_id
            JOIN account_account aa ON aa.id = aml.account_id
            JOIN account_journal aj ON aj.id = aml.journal_id
            LEFT JOIN res_partner rp ON rp.id = aml.partner_id
            WHERE am.state = 'posted'
              AND aml.company_id = %s
              AND aa.account_type IN %s
              AND aml.date >= %s
              AND aml.date <= %s
              {journal_clause}
            ORDER BY aml.date, am.name
        """, params)

        rows = self.env.cr.fetchall()

        lines = []
        seq = 0

        # Opening balance line
        seq += 1
        lines.append({
            "book_id": self.id,
            "sequence": seq,
            "name": "Opening Balance",
            "is_bold": True,
            "balance": opening_balance,
        })

        running_balance = opening_balance
        for date, move_name, description, partner_name, debit, credit in rows:
            seq += 1
            running_balance += debit - credit
            lines.append({
                "book_id": self.id,
                "sequence": seq,
                "date": date,
                "move_name": move_name,
                "name": description,
                "partner_name": partner_name,
                "debit": debit,
                "credit": credit,
                "balance": running_balance,
            })

        # Closing balance
        seq += 1
        lines.append({
            "book_id": self.id,
            "sequence": seq,
            "name": "Closing Balance",
            "is_bold": True,
            "balance": running_balance,
        })

        self.env["cash.bank.book.line"].create(lines)


class CashBankBookLine(models.TransientModel):
    _name = "cash.bank.book.line"
    _description = "Cash/Bank Book Line"
    _order = "sequence"

    book_id = fields.Many2one(
        "cash.bank.book", string="Book", ondelete="cascade"
    )
    sequence = fields.Integer()
    date = fields.Date(string="Date")
    move_name = fields.Char(string="Document Number")
    name = fields.Char(string="Description")
    partner_name = fields.Char(string="Partner")
    debit = fields.Float(string="Debit")
    credit = fields.Float(string="Credit")
    balance = fields.Float(string="Balance")
    is_bold = fields.Boolean(default=False)

    def action_export_excel(self):
        """Export cash/bank book to Excel."""
        domain = self.env.context.get('active_domain')
        if not domain:
            if not self:
                raise UserError(_("Cannot create Excel file."))
            domain = [('id', 'in', self.ids)]
        lines = self.search(domain, order='sequence')
        parent_ids = {pid for pid in self.mapped('book_id').ids if pid}
        if parent_ids:
            lines = lines.filtered(lambda l: l.book_id.id in parent_ids)
        if not lines or openpyxl is None:
            raise UserError(_("Cannot create Excel file."))

        book = lines[0].book_id
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = (book.name or "Cash Book")[:31]

        header_font = Font(bold=True, size=14)
        sub_font = Font(size=11, italic=True)
        col_font = Font(bold=True, size=10, color="FFFFFF")
        col_fill = PatternFill(start_color="2E86C1", end_color="2E86C1", fill_type="solid")
        bold_font = Font(bold=True, size=10)
        normal_font = Font(size=10)

        columns = [
            ("date", "Date", 12),
            ("move_name", "Doc No.", 16),
            ("partner_name", "Partner", 25),
            ("name", "Description", 40),
            ("debit", "Debit", 16),
            ("credit", "Credit", 16),
            ("balance", "Balance", 16),
        ]

        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(columns))
        ws.cell(row=1, column=1, value=book.name or "Cash Book").font = header_font
        ws.cell(row=1, column=1).alignment = Alignment(horizontal="center")

        if book.date_from and book.date_to:
            ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(columns))
            ws.cell(row=2, column=1,
                    value=f"From {book.date_from.strftime('%d/%m/%Y')} to {book.date_to.strftime('%d/%m/%Y')}").font = sub_font
            ws.cell(row=2, column=1).alignment = Alignment(horizontal="center")

        for ci, (f, label, w) in enumerate(columns, 1):
            cell = ws.cell(row=4, column=ci, value=label)
            cell.font = col_font
            cell.fill = col_fill
            cell.alignment = Alignment(horizontal="center")
            ws.column_dimensions[get_column_letter(ci)].width = w

        num_fields = {"debit", "credit", "balance"}
        for ri, line in enumerate(lines, 5):
            for ci, (f, label, w) in enumerate(columns, 1):
                val = getattr(line, f, "") or ""
                if f == "date" and val:
                    val = val.strftime("%d/%m/%Y")
                elif f in num_fields:
                    val = val if val else 0
                cell = ws.cell(row=ri, column=ci, value=val)
                cell.font = bold_font if line.is_bold else normal_font
                if f in num_fields:
                    cell.number_format = "#,##0"
                    cell.alignment = Alignment(horizontal="right")

        ws.freeze_panes = "A5"

        output = io.BytesIO()
        wb.save(output)
        data = base64.b64encode(output.getvalue())

        date_str = book.date_to.strftime("%Y%m%d") if book.date_to else "report"
        filename = f"{book.book_type}_book_{date_str}.xlsx"

        attachment = self.env["ir.attachment"].create({
            "name": filename,
            "type": "binary",
            "datas": data,
            "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        })
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{attachment.id}?download=true",
            "target": "new",
        }
