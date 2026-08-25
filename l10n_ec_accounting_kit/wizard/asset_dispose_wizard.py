from odoo import models, fields, api, _
from odoo.exceptions import UserError


class AssetDisposeWizard(models.TransientModel):
    _name = 'asset.dispose.wizard'
    _description = 'Fixed Asset Disposal Wizard'

    asset_id = fields.Many2one('asset', string='Asset', required=True, readonly=True)
    asset_name = fields.Char(related='asset_id.name')
    original_value = fields.Monetary(related='asset_id.original_value')
    book_value = fields.Monetary(related='asset_id.book_value')
    accumulated_dep = fields.Monetary(related='asset_id.accumulated_depreciation')
    currency_id = fields.Many2one(related='asset_id.currency_id')

    dispose_date = fields.Date('Disposal Date', required=True, default=fields.Date.today)
    dispose_reason = fields.Selection([
        ('sold', 'Sold'),
        ('scrapped', 'Scrapped'),
    ], string='Method', required=True, default='sold')
    sale_value = fields.Monetary('Proceeds Received')
    loss_account_id = fields.Many2one('account.account', string='Other Expense Account (811)',
                                      required=True,
                                      help='Record remaining book value - typically account 811')
    sale_account_id = fields.Many2one('account.account', string='Cash/Receivable Account (111/131)',
                                      help='Account used to record disposal proceeds')
    gain_account_id = fields.Many2one('account.account', string='Other Income Account (711)',
                                      help='Record disposal income - typically account 711')

    def action_dispose(self):
     
        self.ensure_one()
        asset = self.asset_id

        if asset.state not in ('open', 'close'):
            raise UserError(_('Only assets that are currently in use or have been fully depreciated may be disposed of.'))

        # Post any remaining depreciation up to dispose date
        lines_to_post = asset.depreciation_line_ids.filtered(
            lambda l: not l.move_id and l.depreciation_date <= self.dispose_date
        )
        for line in lines_to_post:
            line.action_create_move()

        # Remove future unposted lines
        asset.depreciation_line_ids.filtered(lambda l: not l.move_id).unlink()

        # Recalculate
        accumulated = sum(
            l.amount for l in asset.depreciation_line_ids if l.move_id
        )
        nbv = asset.original_value - accumulated

        move_lines = []

        # Debit accumulated depreciation account (214x)
        if accumulated > 0:
            move_lines.append((0, 0, {
                'name': f'Asset - {asset.name}',
                'account_id': asset.depreciation_account_id.id,
                'debit': accumulated,
                'credit': 0,
            }))

        # Debit other expense account (811) with remaining book value
        if nbv > 0:
            move_lines.append((0, 0, {
                'name': f'Residual Value - {asset.name}',
                'account_id': self.loss_account_id.id,
                'debit': nbv,
                'credit': 0,
            }))

        # Credit asset cost account (211x)
        move_lines.append((0, 0, {
            'name': f'Asset Disposal - {asset.name}',
            'account_id': asset.asset_account_id.id,
            'debit': 0,
            'credit': asset.original_value,
        }))

        # Disposal proceeds (if sold)
        if self.sale_value > 0:
            if not self.sale_account_id or not self.gain_account_id:
                raise UserError(_(
                    'Please select Cash/Receivable Account and Other Income Account when there is proceeds from disposal.'
                ))
            # Debit cash/receivable account (111/131)
            move_lines.append((0, 0, {
                'name': f'Sale Proceeds - {asset.name}',
                'account_id': self.sale_account_id.id,
                'debit': self.sale_value,
                'credit': 0,
            }))
            # Credit other income account (711)
            move_lines.append((0, 0, {
                'name': f'Gain on Disposal - {asset.name}',
                'account_id': self.gain_account_id.id,
                'debit': 0,
                'credit': self.sale_value,
            }))

        move = self.env['account.move'].create({
            'journal_id': asset.journal_id.id,
            'date': self.dispose_date,
            'ref': f'{dict(self._fields["dispose_reason"].selection)[self.dispose_reason]} {asset.code} - {asset.name}',
            'move_type': 'entry',
            'line_ids': move_lines,
        })
        move.action_post()

        asset.write({
            'state': 'disposed',
            'dispose_date': self.dispose_date,
        })
        return {'type': 'ir.actions.act_window_close'}


class AssetProductionWizard(models.TransientModel):
    _name = 'asset.production.wizard'
    _description = 'Production-Based Depreciation Wizard'

    asset_id = fields.Many2one('asset', string='Asset', required=True, readonly=True)
    currency_id = fields.Many2one(related='asset_id.currency_id')
    depreciation_date = fields.Date('Recognition Date', required=True,
                                    default=fields.Date.today)
    production_qty = fields.Float('Current Period Production Quantity', required=True)
    amount = fields.Monetary('Depreciation Amount', compute='_compute_amount',
                             store=True, readonly=False)

    @api.depends('production_qty', 'asset_id')
    def _compute_amount(self):
        for wiz in self:
            asset = wiz.asset_id
            if asset and wiz.production_qty and asset.production_capacity:
                depreciable = asset.original_value - asset.salvage_value
                unit_rate = depreciable / asset.production_capacity
                wiz.amount = round(unit_rate * wiz.production_qty, 0)
            else:
                wiz.amount = 0

    def action_confirm(self):
        self.ensure_one()
        asset = self.asset_id

        if asset.state != 'open':
            raise UserError(_('Only assets that are currently in use may be depreciated.'))
        if self.amount <= 0:
            raise UserError(_('Depreciation Amount must be greater than 0.'))

        depreciable = asset.original_value - asset.salvage_value
        prev_total = sum(l.amount for l in asset.depreciation_line_ids)
        new_cumulative = prev_total + self.amount

        if new_cumulative > depreciable:
            raise UserError(_(
                'Total Depreciation (%(total)s) exceeds depreciable amount (%(dep)s).',
                total=new_cumulative, dep=depreciable,
            ))

        seq = len(asset.depreciation_line_ids) + 1
        line = self.env['asset.depreciation.line'].create({
            'asset_id': asset.id,
            'sequence': seq,
            'name': f'Production depreciation period {seq} (Qty: {self.production_qty:,.0f})',
            'depreciation_date': self.depreciation_date,
            'amount': self.amount,
            'cumulative_amount': new_cumulative,
            'remaining_value': max(depreciable - new_cumulative, 0),
        })
        line.action_create_move()

        if new_cumulative >= depreciable:
            asset.state = 'close'

        return {'type': 'ir.actions.act_window_close'}