import logging

from odoo import api, fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class BankReconciliation(models.TransientModel):
    """Bank reconciliation auto-matching.

    Auto-match bank statement lines against open invoices/bills
    using amount, reference, and partner matching rules.
    """
    _name = 'bank.reconciliation'
    _description = 'Bank Reconciliation'

    journal_id = fields.Many2one(
        'account.journal', string='Bank Journal',
        required=True, domain=[('type', '=', 'bank')],
    )
    date_from = fields.Date(string='From Date')
    date_to = fields.Date(string='To Date')
    match_amount = fields.Boolean(string='Match by Amount', default=True,
                                  help='Find invoices/bills with matching amount')
    match_ref = fields.Boolean(string='Match by Reference', default=True,
                               help='Find invoices/bills where document number matches transaction content')
    match_partner = fields.Boolean(string='Match by Partner', default=True,
                                   help='Prioritize invoices for partner assigned on bank line')
    tolerance = fields.Float(string='Tolerance', default=0,
                             help='Maximum difference between the bank line and the invoice')
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    result_ids = fields.One2many('bank.reconciliation.result', 'wizard_id')
    matched_count = fields.Integer(string='Matched Lines', readonly=True)
    total_count = fields.Integer(string='Total Lines', readonly=True)

    def action_match(self):
        """Find and suggest matches for unreconciled bank statement lines."""
        self.ensure_one()
        self.result_ids.unlink()

        BStLine = self.env['account.bank.statement.line']
        domain = [
            ('journal_id', '=', self.journal_id.id),
            ('is_reconciled', '=', False),
        ]
        if self.date_from:
            domain.append(('date', '>=', self.date_from))
        if self.date_to:
            domain.append(('date', '<=', self.date_to))

        st_lines = BStLine.search(domain, order='date, id')
        if not st_lines:
            raise UserError(_("No unreconciled bank statement lines found."))

        results = []
        matched = 0

        for stl in st_lines:
            match, match_type = self._find_match(stl)
            vals = {
                'wizard_id': self.id,
                'st_line_id': stl.id,
                'date': stl.date,
                'payment_ref': stl.payment_ref or '',
                'amount': stl.amount,
                'partner_id': stl.partner_id.id if stl.partner_id else False,
            }
            if match:
                vals['matched_move_id'] = match.id
                vals['matched_move_name'] = match.name
                vals['matched_amount'] = match.amount_residual
                vals['match_type'] = match_type
                vals['state'] = 'matched'
                matched += 1
            else:
                vals['state'] = 'unmatched'

            results.append(vals)

        self.env['bank.reconciliation.result'].create(results)
        self.matched_count = matched
        self.total_count = len(st_lines)

        return {
            'name': _("Reconciliation Results (%d/%d matched)") % (matched, len(st_lines)),
            'type': 'ir.actions.act_window',
            'res_model': 'bank.reconciliation.result',
            'view_mode': 'list',
            'domain': [('wizard_id', '=', self.id)],
            'target': 'current',
        }

    def _find_match(self, st_line):
        """Find best matching invoice/bill for a bank statement line.

        Priority: reference match > partner+amount > amount only
        :return: tuple (matched move or False, match type)
        """
        Move = self.env['account.move']
        amount = st_line.amount
        is_inbound = amount > 0

        # Base domain: posted, has residual, correct type
        base_domain = [
            ('state', '=', 'posted'),
            ('amount_residual', '>', 0),
            ('company_id', '=', self.company_id.id),
        ]
        if is_inbound:
            base_domain.append(('move_type', 'in', ['out_invoice', 'in_refund']))
        else:
            base_domain.append(('move_type', 'in', ['in_invoice', 'out_refund']))

        abs_amount = abs(amount)

        # Strategy 1: Match by reference
        if self.match_ref and st_line.payment_ref:
            ref = st_line.payment_ref.strip()
            ref_moves = Move.search(base_domain + [
                '|', ('name', 'ilike', ref), ('ref', 'ilike', ref),
            ], limit=5)
            if ref_moves:
                # If also matching amount, prefer exact amount match
                if self.match_amount:
                    for mv in ref_moves:
                        if abs(mv.amount_residual - abs_amount) <= self.tolerance:
                            return mv, 'ref'
                return ref_moves[0], 'ref'

        # Strategy 2: Match by partner + amount
        if self.match_partner and st_line.partner_id and self.match_amount:
            partner_amount_moves = Move.search(base_domain + [
                ('partner_id', '=', st_line.partner_id.id),
                ('amount_residual', '>=', abs_amount - self.tolerance),
                ('amount_residual', '<=', abs_amount + self.tolerance),
            ], order='date asc', limit=1)
            if partner_amount_moves:
                return partner_amount_moves[0], 'partner_amount'

        # Strategy 3: Amount only
        if self.match_amount:
            amount_moves = Move.search(base_domain + [
                ('amount_residual', '>=', abs_amount - self.tolerance),
                ('amount_residual', '<=', abs_amount + self.tolerance),
            ], order='date asc', limit=1)
            if amount_moves:
                return amount_moves[0], 'amount'

        return False, False

    def action_reconcile_matched(self):
        """Auto-reconcile all matched lines."""
        self.ensure_one()
        matched_results = self.result_ids.filtered(lambda r: r.state == 'matched' and r.matched_move_id)
        if not matched_results:
            raise UserError(_("No matched lines to reconcile."))

        reconciled = 0
        errors = []
        for result in matched_results:
            try:
                st_line = result.st_line_id
                move = result.matched_move_id
                # Find the receivable/payable line on the invoice
                account_types = ['asset_receivable'] if move.move_type in ('out_invoice', 'in_refund') else ['liability_payable']
                move_lines = move.line_ids.filtered(
                    lambda l: l.account_id.account_type in account_types
                    and not l.reconciled
                    and l.amount_residual != 0
                )
                liquidity_lines, suspense_lines, other_lines = st_line._seek_for_lines()
                to_reconcile = liquidity_lines + move_lines
                if len(to_reconcile) >= 2:
                    to_reconcile.reconcile()
                    result.state = 'reconciled'
                    reconciled += 1
                else:
                    errors.append(_('%s: no open receivable/payable line found.') % (result.payment_ref or move.name))
            except Exception as e:
                _logger.exception("Bank reconciliation failed for statement line %s", result.st_line_id.id)
                errors.append(f'{result.payment_ref}: {str(e)[:100]}')

        msg = _("Reconciled %(reconciled)d/%(total)d lines.",
                reconciled=reconciled, total=len(matched_results))
        if errors:
            msg += '\n\n' + _("Errors:") + '\n'.join(errors[:10])

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _("Bank Reconciliation"),
                'message': msg,
                'type': 'success' if not errors else 'warning',
                'sticky': bool(errors),
            },
        }


class BankReconciliationResult(models.TransientModel):
    _name = 'bank.reconciliation.result'
    _description = 'Bank Reconciliation Result'
    _order = 'date, id'

    wizard_id = fields.Many2one('bank.reconciliation', ondelete='cascade')
    st_line_id = fields.Many2one('account.bank.statement.line', string='Bank Line', readonly=True)
    date = fields.Date(string='Date', readonly=True)
    payment_ref = fields.Char(string='Transaction Description', readonly=True)
    amount = fields.Float(string='Amount', readonly=True)
    partner_id = fields.Many2one('res.partner', string='Partner', readonly=True)
    matched_move_id = fields.Many2one('account.move', string='Matched Invoice', readonly=True)
    matched_move_name = fields.Char(string='Invoice Number', readonly=True)
    matched_amount = fields.Float(string='Invoice Amount', readonly=True)
    match_type = fields.Selection([
        ('ref', 'Reference'),
        ('partner_amount', 'Partner + Amount'),
        ('amount', 'Amount'),
    ], string='Match Method', readonly=True)
    state = fields.Selection([
        ('matched', 'Matched'),
        ('unmatched', 'Unmatched'),
        ('reconciled', 'Reconciled'),
    ], string='Status', default='unmatched', readonly=True)
