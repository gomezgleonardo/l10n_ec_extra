import base64
import io
from datetime import timedelta

from odoo import api, fields, models, _
from odoo.exceptions import UserError

try:
    import openpyxl
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter
except ImportError:
    openpyxl = None


class PartnerDetailLedger(models.TransientModel):
    """Partner detail ledger - Form S31-DN (TT 200/2014).

    Shows detailed receivable/payable transactions per partner
    with opening balance, period movements, and closing balance.
    """
    _name = 'partner.detail.ledger'
    _description = 'Partner Detail Ledger (S31-DN)'
    _order = 'partner_name, date'

    wizard_id = fields.Many2one('partner.detail.ledger.wizard', ondelete='cascade')
    partner_id = fields.Many2one('res.partner', string='Partner', readonly=True)
    partner_name = fields.Char(string='Partner Name', readonly=True)
    partner_vat = fields.Char(string='Tax ID', readonly=True)
    date = fields.Date(string='Date', readonly=True)
    move_name = fields.Char(string='Document Number', readonly=True)
    move_ref = fields.Char(string='Description', readonly=True)
    account_code = fields.Char(string='Contra Account', readonly=True)
    debit = fields.Float(string='Debit', readonly=True)
    credit = fields.Float(string='Credit', readonly=True)
    balance = fields.Float(string='Balance', readonly=True)
    is_opening = fields.Boolean(string='Opening Balance', readonly=True)
    is_total = fields.Boolean(string='Total', readonly=True)
    move_id = fields.Many2one('account.move', string='Entry', readonly=True)


class PartnerDetailLedgerWizard(models.TransientModel):
    _name = 'partner.detail.ledger.wizard'
    _description = 'Partner Detail Ledger Parameters'

    date_from = fields.Date(string='From Date', required=True,
                            default=lambda self: fields.Date.today().replace(month=1, day=1))
    date_to = fields.Date(string='To Date', required=True,
                          default=fields.Date.today)
    account_type = fields.Selection([
        ('receivable', 'Receivable (Account 131)'),
        ('payable', 'Payable (Account 331)'),
    ], string='Debt Type', required=True, default='receivable')
    partner_ids = fields.Many2many('res.partner', string='Partner',
                                   help='Leave blank = all partners with balance')
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    line_ids = fields.One2many('partner.detail.ledger', 'wizard_id')
    excel_file = fields.Binary(string='Excel File', readonly=True)
    excel_filename = fields.Char()

    def action_generate(self):
        self.ensure_one()
        self.line_ids.unlink()

        account_type = 'asset_receivable' if self.account_type == 'receivable' else 'liability_payable'
        company_id = self.company_id.id
        d_from = self.date_from
        d_to = self.date_to

        # Find partners with transactions
        domain = [
            ('account_id.account_type', '=', account_type),
            ('company_id', '=', company_id),
            ('parent_state', '=', 'posted'),
        ]
        if self.partner_ids:
            domain.append(('partner_id', 'in', self.partner_ids.ids))

        partner_ids = self.env['account.move.line'].search(domain).mapped('partner_id')
        if not partner_ids:
            raise UserError(_("No debt data found for the selected period."))

        lines = []
        for partner in partner_ids.sorted('name'):
            # Opening balance (before date_from)
            self.env.cr.execute("""
                SELECT COALESCE(SUM(l.debit), 0), COALESCE(SUM(l.credit), 0)
                FROM account_move_line l
                JOIN account_move m ON l.move_id = m.id
                JOIN account_account a ON l.account_id = a.id
                WHERE m.state = 'posted'
                  AND a.account_type = %s
                  AND l.company_id = %s
                  AND l.partner_id = %s
                  AND l.date < %s
            """, [account_type, company_id, partner.id, d_from])
            open_debit, open_credit = self.env.cr.fetchone()
            opening = open_debit - open_credit

            lines.append({
                'wizard_id': self.id,
                'partner_id': partner.id,
                'partner_name': partner.name,
                'partner_vat': partner.vat or '',
                'date': d_from - timedelta(days=1),
                'move_name': '',
                'move_ref': 'Opening Balance',
                'account_code': '',
                'debit': open_debit if opening > 0 else 0,
                'credit': open_credit if opening < 0 else 0,
                'balance': opening,
                'is_opening': True,
            })

            # Period transactions
            running = opening
            move_lines = self.env['account.move.line'].search([
                ('account_id.account_type', '=', account_type),
                ('company_id', '=', company_id),
                ('partner_id', '=', partner.id),
                ('parent_state', '=', 'posted'),
                ('date', '>=', d_from),
                ('date', '<=', d_to),
            ], order='date, id')

            period_debit = 0
            period_credit = 0
            for ml in move_lines:
                running += ml.debit - ml.credit
                period_debit += ml.debit
                period_credit += ml.credit

                # Find contra account
                contra_lines = ml.move_id.line_ids.filtered(lambda x: x.id != ml.id)
                contra_code = ', '.join(contra_lines.mapped(lambda x: x.account_id.code or ''))

                lines.append({
                    'wizard_id': self.id,
                    'partner_id': partner.id,
                    'partner_name': partner.name,
                    'partner_vat': partner.vat or '',
                    'date': ml.date,
                    'move_name': ml.move_id.name or '',
                    'move_ref': ml.name or ml.move_id.ref or '',
                    'account_code': contra_code[:50],
                    'debit': ml.debit,
                    'credit': ml.credit,
                    'balance': running,
                    'move_id': ml.move_id.id,
                })

            # Totals row
            lines.append({
                'wizard_id': self.id,
                'partner_id': partner.id,
                'partner_name': partner.name,
                'partner_vat': partner.vat or '',
                'date': d_to,
                'move_name': '',
                'move_ref': f'Total {partner.name}',
                'account_code': '',
                'debit': period_debit,
                'credit': period_credit,
                'balance': running,
                'is_total': True,
            })

        self.env['partner.detail.ledger'].create(lines)

        return {
            'name': _("Partner Detail Ledger (S31-DN)"),
            'type': 'ir.actions.act_window',
            'res_model': 'partner.detail.ledger',
            'view_mode': 'list',
            'domain': [('wizard_id', '=', self.id)],
            'context': {'search_default_group_partner': 1},
            'target': 'current',
        }

    def action_export_excel(self):
        self.ensure_one()
        if not self.line_ids:
            self.action_generate()
        if not openpyxl:
            raise UserError("openpyxl library required for Excel export.")

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'S31-DN'

        header_font = Font(bold=True, size=11)
        title_font = Font(bold=True, size=14)
        border = Border(
            left=Side(style='thin'), right=Side(style='thin'),
            top=Side(style='thin'), bottom=Side(style='thin'),
        )
        header_fill = PatternFill(start_color='4472C4', end_color='4472C4', fill_type='solid')
        total_fill = PatternFill(start_color='D9E2F3', end_color='D9E2F3', fill_type='solid')

        # Title
        type_label = 'Receivable (Account 131)' if self.account_type == 'receivable' else 'Payable (Account 331)'
        ws.merge_cells('A1:H1')
        ws['A1'] = f'PARTNER DETAIL LEDGER - {type_label}'
        ws['A1'].font = title_font
        ws['A1'].alignment = Alignment(horizontal='center')

        ws.merge_cells('A2:H2')
        ws['A2'] = f'From {self.date_from.strftime("%d/%m/%Y")} to {self.date_to.strftime("%d/%m/%Y")}'
        ws['A2'].alignment = Alignment(horizontal='center')

        # Headers
        headers = ['Partner', 'Tax ID', 'Date', 'Document Number', 'Description', 'Contra Account', 'Debit', 'Credit', 'Balance']
        for col, h in enumerate(headers, 1):
            cell = ws.cell(row=4, column=col, value=h)
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = header_fill
            cell.border = border
            cell.alignment = Alignment(horizontal='center')

        row = 5
        for line in self.line_ids:
            vals = [
                line.partner_name if line.is_opening else '',
                line.partner_vat if line.is_opening else '',
                line.date.strftime('%d/%m/%Y') if line.date and not line.is_opening else '',
                line.move_name,
                line.move_ref,
                line.account_code,
                line.debit,
                line.credit,
                line.balance,
            ]
            for col, val in enumerate(vals, 1):
                cell = ws.cell(row=row, column=col, value=val)
                cell.border = border
                if line.is_total:
                    cell.fill = total_fill
                    cell.font = Font(bold=True)
                if col in (7, 8, 9):
                    cell.number_format = '#,##0'
            row += 1

        # Auto-width
        for col in range(1, 10):
            ws.column_dimensions[get_column_letter(col)].width = 15

        output = io.BytesIO()
        wb.save(output)
        self.excel_file = base64.b64encode(output.getvalue())
        self.excel_filename = f'S31_DN_{self.date_from}_{self.date_to}.xlsx'

        return {
            'type': 'ir.actions.act_url',
            'url': f'/web/content?model=partner.detail.ledger.wizard&id={self.id}'
                   f'&field=excel_file&filename_field=excel_filename&download=true',
            'target': 'self',
        }


class VnPartnerSummaryLedger(models.TransientModel):
    """Partner summary ledger - Form S32-DN (TT 200/2014).

    Summary of receivable/payable by partner with opening, period, closing.
    """
    _name = 'partner.summary.ledger'
    _description = 'Partner Summary Ledger (S32-DN)'
    _order = 'partner_name'

    wizard_id = fields.Many2one('partner.summary.ledger.wizard', ondelete='cascade')
    partner_id = fields.Many2one('res.partner', string='Partner', readonly=True)
    partner_name = fields.Char(string='Partner Name', readonly=True)
    partner_vat = fields.Char(string='Tax ID', readonly=True)
    open_debit = fields.Float(string='Opening Debit', readonly=True)
    open_credit = fields.Float(string='Opening Credit', readonly=True)
    period_debit = fields.Float(string='Period Debit', readonly=True)
    period_credit = fields.Float(string='Period Credit', readonly=True)
    close_debit = fields.Float(string='Closing Debit', readonly=True)
    close_credit = fields.Float(string='Closing Credit', readonly=True)
    is_total = fields.Boolean(readonly=True)


class VnPartnerSummaryLedgerWizard(models.TransientModel):
    _name = 'partner.summary.ledger.wizard'
    _description = 'Partner Summary Ledger Parameters'

    date_from = fields.Date(string='From Date', required=True,
                            default=lambda self: fields.Date.today().replace(month=1, day=1))
    date_to = fields.Date(string='To Date', required=True,
                          default=fields.Date.today)
    account_type = fields.Selection([
        ('receivable', 'Receivable (Account 131)'),
        ('payable', 'Payable (Account 331)'),
    ], string='Debt Type', required=True, default='receivable')
    partner_ids = fields.Many2many('res.partner', string='Partner')
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    line_ids = fields.One2many('partner.summary.ledger', 'wizard_id')
    excel_file = fields.Binary(string='Excel File', readonly=True)
    excel_filename = fields.Char()

    def action_generate(self):
        self.ensure_one()
        self.line_ids.unlink()

        account_type = 'asset_receivable' if self.account_type == 'receivable' else 'liability_payable'
        company_id = self.company_id.id
        d_from = self.date_from
        d_to = self.date_to

        # Find all partners with transactions
        domain = [
            ('account_id.account_type', '=', account_type),
            ('company_id', '=', company_id),
            ('parent_state', '=', 'posted'),
        ]
        if self.partner_ids:
            domain.append(('partner_id', 'in', self.partner_ids.ids))

        partner_ids = self.env['account.move.line'].search(domain).mapped('partner_id')
        if not partner_ids:
            raise UserError(_("No debt data found."))

        lines = []
        total_od = total_oc = total_pd = total_pc = total_cd = total_cc = 0

        for partner in partner_ids.sorted('name'):
            # Opening balance
            self.env.cr.execute("""
                SELECT COALESCE(SUM(l.debit), 0), COALESCE(SUM(l.credit), 0)
                FROM account_move_line l
                JOIN account_move m ON l.move_id = m.id
                JOIN account_account a ON l.account_id = a.id
                WHERE m.state = 'posted'
                  AND a.account_type = %s
                  AND l.company_id = %s
                  AND l.partner_id = %s
                  AND l.date < %s
            """, [account_type, company_id, partner.id, d_from])
            od_raw, oc_raw = self.env.cr.fetchone()
            opening = od_raw - oc_raw

            # Period movements
            self.env.cr.execute("""
                SELECT COALESCE(SUM(l.debit), 0), COALESCE(SUM(l.credit), 0)
                FROM account_move_line l
                JOIN account_move m ON l.move_id = m.id
                JOIN account_account a ON l.account_id = a.id
                WHERE m.state = 'posted'
                  AND a.account_type = %s
                  AND l.company_id = %s
                  AND l.partner_id = %s
                  AND l.date >= %s AND l.date <= %s
            """, [account_type, company_id, partner.id, d_from, d_to])
            pd, pc = self.env.cr.fetchone()

            closing = opening + pd - pc

            od = opening if opening > 0 else 0
            oc = -opening if opening < 0 else 0
            cd = closing if closing > 0 else 0
            cc = -closing if closing < 0 else 0

            total_od += od
            total_oc += oc
            total_pd += pd
            total_pc += pc
            total_cd += cd
            total_cc += cc

            lines.append({
                'wizard_id': self.id,
                'partner_id': partner.id,
                'partner_name': partner.name,
                'partner_vat': partner.vat or '',
                'open_debit': od,
                'open_credit': oc,
                'period_debit': pd,
                'period_credit': pc,
                'close_debit': cd,
                'close_credit': cc,
            })

        # Total row
        lines.append({
            'wizard_id': self.id,
            'partner_name': 'TOTAL',
            'open_debit': total_od,
            'open_credit': total_oc,
            'period_debit': total_pd,
            'period_credit': total_pc,
            'close_debit': total_cd,
            'close_credit': total_cc,
            'is_total': True,
        })

        self.env['partner.summary.ledger'].create(lines)

        return {
            'name': _("Partner Summary Ledger (S32-DN)"),
            'type': 'ir.actions.act_window',
            'res_model': 'partner.summary.ledger',
            'view_mode': 'list',
            'domain': [('wizard_id', '=', self.id)],
            'target': 'current',
        }

    def action_export_excel(self):
        self.ensure_one()
        if not self.line_ids:
            self.action_generate()
        if not openpyxl:
            raise UserError("openpyxl library required for Excel export.")

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'S32-DN'

        title_font = Font(bold=True, size=14)
        border = Border(
            left=Side(style='thin'), right=Side(style='thin'),
            top=Side(style='thin'), bottom=Side(style='thin'),
        )
        header_fill = PatternFill(start_color='4472C4', end_color='4472C4', fill_type='solid')
        total_fill = PatternFill(start_color='D9E2F3', end_color='D9E2F3', fill_type='solid')

        type_label = 'Receivable (Account 131)' if self.account_type == 'receivable' else 'Payable (Account 331)'
        ws.merge_cells('A1:H1')
        ws['A1'] = f'PARTNER SUMMARY LEDGER - {type_label}'
        ws['A1'].font = title_font
        ws['A1'].alignment = Alignment(horizontal='center')

        ws.merge_cells('A2:H2')
        ws['A2'] = f'From {self.date_from.strftime("%d/%m/%Y")} to {self.date_to.strftime("%d/%m/%Y")}'
        ws['A2'].alignment = Alignment(horizontal='center')

        # Multi-row headers
        headers_row1 = ['Partner', 'Tax ID', 'Opening Balance', '', 'Period Changes', '', 'Closing Balance', '']
        headers_row2 = ['', '', 'Debit', 'Credit', 'Debit', 'Credit', 'Debit', 'Credit']
        ws.merge_cells('C4:D4')
        ws.merge_cells('E4:F4')
        ws.merge_cells('G4:H4')

        for col, h in enumerate(headers_row1, 1):
            cell = ws.cell(row=4, column=col, value=h)
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = header_fill
            cell.border = border
            cell.alignment = Alignment(horizontal='center')

        for col, h in enumerate(headers_row2, 1):
            cell = ws.cell(row=5, column=col, value=h)
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = header_fill
            cell.border = border
            cell.alignment = Alignment(horizontal='center')

        row = 6
        for line in self.line_ids:
            vals = [line.partner_name, line.partner_vat,
                    line.open_debit, line.open_credit,
                    line.period_debit, line.period_credit,
                    line.close_debit, line.close_credit]
            for col, val in enumerate(vals, 1):
                cell = ws.cell(row=row, column=col, value=val)
                cell.border = border
                if line.is_total:
                    cell.fill = total_fill
                    cell.font = Font(bold=True)
                if col >= 3:
                    cell.number_format = '#,##0'
            row += 1

        for col in range(1, 9):
            ws.column_dimensions[get_column_letter(col)].width = 18

        output = io.BytesIO()
        wb.save(output)
        self.excel_file = base64.b64encode(output.getvalue())
        self.excel_filename = f'S32_DN_{self.date_from}_{self.date_to}.xlsx'

        return {
            'type': 'ir.actions.act_url',
            'url': f'/web/content?model=partner.summary.ledger.wizard&id={self.id}'
                   f'&field=excel_file&filename_field=excel_filename&download=true',
            'target': 'self',
        }
