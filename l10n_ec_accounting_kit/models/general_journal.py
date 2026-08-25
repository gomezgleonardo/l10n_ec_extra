from odoo import _, api, fields, models
from odoo.exceptions import UserError

import base64
import io

try:
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill
    from openpyxl.utils import get_column_letter
except ImportError:
    openpyxl = None


class GeneralJournal(models.TransientModel):
    _name = "general.journal"
    _description = "General Journal"

    name = fields.Char(string="Journal Name", default="General Journal")
    date_from = fields.Date(string="From Date", required=True)
    date_to = fields.Date(string="To Date", required=True)
    journal_ids = fields.Many2many(
        "account.journal", string="Journal",
        help="Leave blank to get all journals",
    )
    company_id = fields.Many2one(
        "res.company", default=lambda self: self.env.company,
    )
    line_ids = fields.One2many(
        "general.journal.line", "journal_report_id", string="Details",
    )

    def generate_lines(self):
        """Generate general journal lines."""
        self.ensure_one()
        self.line_ids.unlink()
        company_id = self.company_id.id or self.env.company.id
        code_key = str((self.company_id or self.env.company).root_id.id)
        lang = self.env.lang or 'en_US'

        # Build journal filter
        journal_clause = ""
        params = [code_key, lang, company_id, self.date_from, self.date_to]
        if self.journal_ids:
            journal_clause = "AND am.journal_id IN %s"
            params.append(tuple(self.journal_ids.ids))

        self.env.cr.execute(f"""
            SELECT
                am.date,
                am.name AS move_name,
                COALESCE(aml.name, '') AS description,
                aa.code_store->>%s AS account_code,
                COALESCE(aa.name->>%s, aa.name->>'en_US', '') AS account_name,
                COALESCE(rp.name, '') AS partner_name,
                aml.debit,
                aml.credit
            FROM account_move_line aml
            JOIN account_move am ON am.id = aml.move_id
            JOIN account_account aa ON aa.id = aml.account_id
            LEFT JOIN res_partner rp ON rp.id = aml.partner_id
            WHERE am.state = 'posted'
              AND aml.company_id = %s
              AND am.date >= %s
              AND am.date <= %s
              {journal_clause}
            ORDER BY am.date, am.name, aml.id
        """, params)

        rows = self.env.cr.fetchall()
        lines = []
        seq = 0
        current_move = None
        move_debit_total = 0
        move_credit_total = 0

        for date, move_name, description, account_code, account_name, partner_name, debit, credit in rows:
            if move_name != current_move:
                # Add subtotal for previous move
                if current_move and (move_debit_total or move_credit_total):
                    seq += 1
                    lines.append({
                        "journal_report_id": self.id,
                        "sequence": seq,
                        "name": f"Total {current_move}",
                        "debit": move_debit_total,
                        "credit": move_credit_total,
                        "is_bold": True,
                        "level": 1,
                    })
                current_move = move_name
                move_debit_total = 0
                move_credit_total = 0

            seq += 1
            move_debit_total += debit
            move_credit_total += credit
            lines.append({
                "journal_report_id": self.id,
                "sequence": seq,
                "date": date,
                "move_name": move_name,
                "name": description or account_name,
                "account_code": account_code,
                "partner_name": partner_name,
                "debit": debit,
                "credit": credit,
                "level": 2,
            })

        # Last move subtotal
        if current_move and (move_debit_total or move_credit_total):
            seq += 1
            lines.append({
                "journal_report_id": self.id,
                "sequence": seq,
                "name": f"Total {current_move}",
                "debit": move_debit_total,
                "credit": move_credit_total,
                "is_bold": True,
                "level": 1,
            })

        # Grand total
        total_debit = sum(l["debit"] for l in lines if l.get("level") == 2)
        total_credit = sum(l["credit"] for l in lines if l.get("level") == 2)
        seq += 1
        lines.append({
            "journal_report_id": self.id,
            "sequence": seq,
            "name": "TOTAL",
            "debit": total_debit,
            "credit": total_credit,
            "is_bold": True,
            "level": 0,
        })

        self.env["general.journal.line"].create(lines)


class GeneralJournalLine(models.TransientModel):
    _name = "general.journal.line"
    _description = "General Journal Line"
    _order = "sequence"

    journal_report_id = fields.Many2one(
        "general.journal", string="General Journal", ondelete="cascade",
    )
    sequence = fields.Integer()
    date = fields.Date(string="Entry Date")
    move_name = fields.Char(string="Document Number")
    name = fields.Char(string="Description")
    account_code = fields.Char(string="Account Code")
    partner_name = fields.Char(string="Partner")
    debit = fields.Float(string="Debit")
    credit = fields.Float(string="Credit")
    is_bold = fields.Boolean(default=False)
    level = fields.Integer(default=2)

    def action_export_excel(self):
        """Export general journal to Excel."""
        domain = self.env.context.get('active_domain')
        if not domain:
            if not self:
                raise UserError(_("Cannot create Excel file."))
            domain = [('id', 'in', self.ids)]
        lines = self.search(domain, order='sequence')
        parent_ids = {pid for pid in self.mapped('journal_report_id').ids if pid}
        if parent_ids:
            lines = lines.filtered(lambda l: l.journal_report_id.id in parent_ids)
        if not lines or openpyxl is None:
            raise UserError(_("Cannot create Excel file."))

        report = lines[0].journal_report_id
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "General Journal"

        header_font = Font(bold=True, size=14)
        sub_font = Font(size=11, italic=True)
        col_font = Font(bold=True, size=10, color="FFFFFF")
        col_fill = PatternFill(start_color="2E86C1", end_color="2E86C1", fill_type="solid")
        bold_font = Font(bold=True, size=10)
        normal_font = Font(size=10)

        columns = [
            ("date", "Entry Date", 12),
            ("move_name", "Doc No.", 18),
            ("name", "Description", 40),
            ("account_code", "Account", 10),
            ("partner_name", "Partner", 25),
            ("debit", "Debit", 18),
            ("credit", "Credit", 18),
        ]

        # Title
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(columns))
        title_cell = ws.cell(row=1, column=1, value="GENERAL JOURNAL")
        title_cell.font = header_font
        title_cell.alignment = Alignment(horizontal="center")

        # Date range
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(columns))
        date_cell = ws.cell(
            row=2, column=1,
            value=f"From {report.date_from.strftime('%d/%m/%Y')} to {report.date_to.strftime('%d/%m/%Y')}",
        )
        date_cell.font = sub_font
        date_cell.alignment = Alignment(horizontal="center")

        # Column headers
        for col_idx, (_, header, width) in enumerate(columns, start=1):
            cell = ws.cell(row=4, column=col_idx, value=header)
            cell.font = col_font
            cell.fill = col_fill
            cell.alignment = Alignment(horizontal="center")
            ws.column_dimensions[get_column_letter(col_idx)].width = width

        # Data rows
        for row_idx, line in enumerate(lines, start=5):
            for col_idx, (field, _, _) in enumerate(columns, start=1):
                value = getattr(line, field, None)
                if field == "date" and value:
                    value = value.strftime("%d/%m/%Y")
                elif field in ("debit", "credit") and not value:
                    value = None
                cell = ws.cell(row=row_idx, column=col_idx, value=value)
                cell.font = bold_font if line.is_bold else normal_font
                if field in ("debit", "credit") and value:
                    cell.number_format = "#,##0"

        ws.freeze_panes = "A5"

        # Write to buffer
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        file_data = base64.b64encode(output.read())

        attachment = self.env["ir.attachment"].create({
            "name": "General_Journal.xlsx",
            "type": "binary",
            "datas": file_data,
            "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        })
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{attachment.id}?download=true",
            "target": "new",
        }
