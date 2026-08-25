import base64
import csv
import io
from datetime import datetime

from odoo import models, fields, api, _
from odoo.exceptions import UserError


class BankStatementImport(models.TransientModel):
    _name = 'bank.statement.import'
    _description = 'Import bank statement from CSV'

    journal_id = fields.Many2one(
        'account.journal',
        string='Bank Journal',
        required=True,
        domain=[('type', '=', 'bank')],
    )
    data_file = fields.Binary(
        string='File CSV',
        required=True,
    )
    filename = fields.Char(string='File Name')
    delimiter = fields.Selection([
        (',', 'Comma (,)'),
        (';', 'Semicolon (;)'),
        ('\t', 'Tab'),
    ], string='Delimiter', default=',', required=True)
    date_format = fields.Selection([
        ('%d/%m/%Y', 'DD/MM/YYYY'),
        ('%m/%d/%Y', 'MM/DD/YYYY'),
        ('%Y-%m-%d', 'YYYY-MM-DD'),
        ('%d-%m-%Y', 'DD-MM-YYYY'),
    ], string='Date Format', default='%d/%m/%Y', required=True)
    col_date = fields.Integer(string='Date Column (0-indexed)', default=0)
    col_label = fields.Integer(string='Label Column', default=1)
    col_amount = fields.Integer(string='Amount Column', default=2)
    col_ref = fields.Integer(string='Reference Column (leave empty to skip)', default=-1)
    skip_header = fields.Boolean(string='Skip Header', default=True)

    @api.model
    def _parse_amount_string(self, raw):
        """Normalize a numeric string to float-parseable form.

        Handles thousand/decimal separators in either convention:
        - '1.234.567' / '1.234.567,89' (dot thousands)
        - '1,234,567' / '1,234,567.89' (comma thousands)
        Returns None if the value cannot be interpreted.
        """
        value = raw.replace(' ', '').replace('\xa0', '')
        # Accounting negatives are wrapped by the caller; ignore parens here
        value = value.lstrip('(').rstrip(')')
        has_dot = '.' in value
        has_comma = ',' in value
        if has_dot and has_comma:
            # The rightmost separator is the decimal one
            if value.rfind(',') > value.rfind('.'):
                value = value.replace('.', '').replace(',', '.')
            else:
                value = value.replace(',', '')
        elif has_comma:
            # Comma only: decimal if it looks like a decimal part (max 2 digits)
            parts = value.split(',')
            if len(parts) == 2 and len(parts[1]) in (1, 2):
                value = value.replace(',', '.')
            else:
                value = value.replace(',', '')
        elif has_dot:
            # Dot only: decimal if single and short fractional part,
            # otherwise treat dots as thousands separators
            parts = value.split('.')
            if not (len(parts) == 2 and len(parts[1]) in (1, 2)):
                value = value.replace('.', '')
        return value or None

    def action_import(self):
        self.ensure_one()

        if not self.data_file:
            raise UserError(_("Please select a CSV file."))

        # Decode the file
        try:
            raw = base64.b64decode(self.data_file)
            # Try utf-8-sig first (handles BOM), fallback to utf-8, then latin-1
            for encoding in ('utf-8-sig', 'utf-8', 'latin-1'):
                try:
                    content = raw.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                raise UserError(_("Cannot read file. Please check encoding (UTF-8)."))
        except Exception as e:
            raise UserError(_("Error reading file: %s") % str(e))

        reader = csv.reader(io.StringIO(content), delimiter=self.delimiter)
        rows = list(reader)

        if self.skip_header and rows:
            rows = rows[1:]

        if not rows:
            raise UserError(_("File CSV does not contain any data."))

        # Validate column indices
        max_col = max(self.col_date, self.col_label, self.col_amount)
        if self.col_ref >= 0:
            max_col = max(max_col, self.col_ref)

        line_vals_list = []
        errors = []

        for idx, row in enumerate(rows, start=2 if self.skip_header else 1):
            if not row or all(not cell.strip() for cell in row):
                continue  # skip empty rows

            if len(row) <= max_col:
                errors.append(_("Row %d: not enough columns (need %d, have %d)") % (idx, max_col + 1, len(row)))
                continue

            # Parse date
            date_str = row[self.col_date].strip()
            try:
                date_val = datetime.strptime(date_str, self.date_format).date()
            except ValueError:
                errors.append(_("Row %d: date '%s' is not in the correct format %s") % (idx, date_str, self.date_format))
                continue

            # Parse amount (accounting format: (1234.56) = -1234.56)
            raw_amount = row[self.col_amount].strip()
            is_paren_negative = raw_amount.startswith('(') and raw_amount.endswith(')')
            amount_str = self._parse_amount_string(raw_amount)
            if amount_str is None:
                errors.append(_("Row %d: amount '%s' is not a valid number") % (idx, raw_amount))
                continue
            if is_paren_negative:
                amount_str = '-' + amount_str
            try:
                amount = float(amount_str)
            except ValueError:
                errors.append(_("Row %d: amount '%s' is not a valid number") % (idx, raw_amount))
                continue

            if amount == 0:
                continue  # skip zero-amount lines

            label = row[self.col_label].strip()
            ref = row[self.col_ref].strip() if self.col_ref >= 0 and self.col_ref < len(row) else ''

            vals = {
                'date': date_val,
                'payment_ref': label,
                'amount': amount,
                'journal_id': self.journal_id.id,
            }
            if ref:
                vals['ref'] = ref

            line_vals_list.append(vals)

        if errors:
            error_msg = _("Errors found while reading the CSV file:\n") + "\n".join(errors[:20])
            if len(errors) > 20:
                error_msg += _("\n... and %d more errors") % (len(errors) - 20)
            raise UserError(error_msg)

        if not line_vals_list:
            raise UserError(_("No valid data found."))

        # Create bank statement lines
        BankStLine = self.env['account.bank.statement.line']
        created_lines = BankStLine.create(line_vals_list)

        return {
            'type': 'ir.actions.act_window',
            'name': _("Imported bank statement lines (%d)") % len(created_lines),
            'res_model': 'account.bank.statement.line',
            'view_mode': 'list,form',
            'domain': [('id', 'in', created_lines.ids)],
            'target': 'current',
        }
