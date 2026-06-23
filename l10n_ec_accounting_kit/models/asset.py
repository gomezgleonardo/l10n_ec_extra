from odoo import models, fields, api, _
from odoo.exceptions import UserError
from odoo.models import Constraint
from dateutil.relativedelta import relativedelta
import math


class AssetCategory(models.Model):
    _name = 'asset.category'
    _description = 'Fixed Asset Categories'

    name = fields.Char('Category Name', required=True)
    asset_type = fields.Selection([
        ('tangible', 'Tangible'),
        ('intangible', 'Intangible'),
        ('finance_lease', 'Finance Lease'),
    ], string='Asset Type', required=True, default='tangible')
    journal_id = fields.Many2one('account.journal', string='Journal',
                                 domain=[('type', '=', 'general')], required=True)
    asset_account_id = fields.Many2one('account.account', string='Asset Account (211x)',
                                       required=True)
    depreciation_account_id = fields.Many2one('account.account', string='Depreciation Account (214x)',
                                              required=True)
    expense_account_id = fields.Many2one('account.account', string='Depreciation Expense Account (6xx)',
                                         required=True)
    method = fields.Selection([
        ('linear', 'Linear'),
        ('declining', 'Declining Balance'),
    ], string='Depreciation Method', default='linear', required=True)
    useful_life = fields.Integer('Useful Life (months)', default=60)
    method_period = fields.Selection([
        ('1', 'Monthly'),
        ('12', 'Annually'),
    ], string='Depreciation Period', default='1', required=True)
    prorata = fields.Boolean('Pro-rata by Start Date', default=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)


class Asset(models.Model):
    _name = 'asset'
    _description = 'Fixed Assets'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'code'

    _code_uniq = Constraint('UNIQUE (code, company_id)', 'Asset code must be unique!')

    name = fields.Char('Asset Name', required=True, tracking=True)
    code = fields.Char('Asset Code', readonly=True, copy=False, default='New')
    category_id = fields.Many2one('asset.category', string='Category',
                                  required=True, tracking=True)
    asset_type = fields.Selection(related='category_id.asset_type', store=True)
    state = fields.Selection([
        ('draft', 'Draft'),
        ('open', 'In Use'),
        ('close', 'Fully Depreciated'),
        ('disposed', 'Disposed'),
    ], string='Status', default='draft', tracking=True, required=True)

    # Dates
    purchase_date = fields.Date('Purchase/Increase Date', required=True, default=fields.Date.today)
    start_date = fields.Date('Depreciation Start Date', required=True, default=fields.Date.today)
    dispose_date = fields.Date('Disposal Date', readonly=True)

    # Values
    original_value = fields.Monetary('Original Value', required=True, tracking=True)
    salvage_value = fields.Monetary('Salvage Value', default=0)
    book_value = fields.Monetary('Book Value', compute='_compute_amounts', store=True)
    accumulated_depreciation = fields.Monetary('Accumulated Depreciation',
                                               compute='_compute_amounts', store=True)

    # Depreciation settings
    method = fields.Selection([
        ('linear', 'Linear'),
        ('declining', 'Declining Balance'),
        ('production', 'Production Units'),
    ], string='Depreciation Method', default='linear', required=True)
    useful_life = fields.Integer('Useful Life (months)', required=True, default=60)
    method_period = fields.Selection([
        ('1', 'Monthly'),
        ('12', 'Annually'),
    ], string='Depreciation Period', default='1', required=True)
    prorata = fields.Boolean('Pro-rata by Start Date', default=True)
    production_capacity = fields.Float('Design Capacity')

    # Accounts
    journal_id = fields.Many2one('account.journal', string='Journal',
                                 domain=[('type', '=', 'general')], required=True)
    asset_account_id = fields.Many2one('account.account', string='Asset Account',
                                       required=True)
    depreciation_account_id = fields.Many2one('account.account', string='Depreciation Account',
                                              required=True)
    expense_account_id = fields.Many2one('account.account', string='Depreciation Expense Account',
                                         required=True)

    # Relations
    partner_id = fields.Many2one('res.partner', string='Supplier')
    invoice_id = fields.Many2one('account.move', string='Original Invoice',
                                 domain=[('move_type', 'in', ('in_invoice', 'in_receipt'))])
    department = fields.Char('Using Department')
    note = fields.Html('Notes')
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company,
                                 required=True)
    currency_id = fields.Many2one('res.currency', related='company_id.currency_id')

    # Lines
    depreciation_line_ids = fields.One2many('asset.depreciation.line', 'asset_id',
                                            string='Depreciation Schedule')
    depreciation_count = fields.Integer(compute='_compute_dep_counts')
    posted_count = fields.Integer(compute='_compute_dep_counts')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('code', 'New') == 'New':
                vals['code'] = self.env['ir.sequence'].next_by_code('asset') or 'New'
        return super().create(vals_list)

    @api.onchange('category_id')
    def _onchange_category(self):
        if self.category_id:
            cat = self.category_id
            self.journal_id = cat.journal_id
            self.asset_account_id = cat.asset_account_id
            self.depreciation_account_id = cat.depreciation_account_id
            self.expense_account_id = cat.expense_account_id
            self.method = cat.method
            self.useful_life = cat.useful_life
            self.method_period = cat.method_period
            self.prorata = cat.prorata

    @api.depends('original_value', 'depreciation_line_ids.move_id',
                 'depreciation_line_ids.amount')
    def _compute_amounts(self):
        for asset in self:
            posted_total = sum(
                line.amount for line in asset.depreciation_line_ids if line.move_id
            )
            asset.accumulated_depreciation = posted_total
            asset.book_value = asset.original_value - posted_total

    @api.depends('depreciation_line_ids', 'depreciation_line_ids.move_id')
    def _compute_dep_counts(self):
        for asset in self:
            asset.depreciation_count = len(asset.depreciation_line_ids)
            asset.posted_count = len(
                asset.depreciation_line_ids.filtered(lambda l: l.move_id)
            )

    # =================== Lifecycle Actions ===================

    def action_confirm(self):
        for asset in self:
            if asset.state != 'draft':
                raise UserError(_("Can only confirm from 'Draft' status."))
            if not asset.depreciation_line_ids and asset.method != 'production':
                asset.compute_depreciation_schedule()
            asset.state = 'open'

    def action_set_to_draft(self):
        for asset in self:
            if any(line.move_id for line in asset.depreciation_line_ids):
                raise UserError(_("Cannot return to draft when depreciation entries have been posted."))
            asset.state = 'draft'

    def action_post_depreciation(self):
        today = fields.Date.today()
        for asset in self:
            if asset.state != 'open':
                continue
            lines = asset.depreciation_line_ids.filtered(
                lambda l: not l.move_id and l.depreciation_date <= today
            )
            for line in lines:
                line.action_create_move()
            if (asset.depreciation_line_ids
                    and all(l.move_id for l in asset.depreciation_line_ids)):
                asset.state = 'close'

    def action_view_entries(self):
        self.ensure_one()
        move_ids = self.depreciation_line_ids.filtered(
            lambda l: l.move_id
        ).mapped('move_id').ids
        return {
            'name': _('Depreciation Entries'),
            'type': 'ir.actions.act_window',
            'res_model': 'account.move',
            'view_mode': 'list,form',
            'domain': [('id', 'in', move_ids)],
        }

    def action_open_dispose_wizard(self):
        self.ensure_one()
        return {
            'name': _('Dispose Asset'),
            'type': 'ir.actions.act_window',
            'res_model': 'asset.dispose.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_asset_id': self.id},
        }

    def action_open_production_wizard(self):
        self.ensure_one()
        return {
            'name': _('Record Production Depreciation'),
            'type': 'ir.actions.act_window',
            'res_model': 'asset.production.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_asset_id': self.id},
        }

    # =================== Depreciation Computation ===================

    def compute_depreciation_schedule(self):
        self.ensure_one()
        if any(line.move_id for line in self.depreciation_line_ids):
            raise UserError(_("Cannot recalculate when depreciation entries have already been posted."))
        if self.method == 'production':
            raise UserError(_(
                "Production method does not pre-calculate depreciation schedule.\n"
                "Use 'Record Production Depreciation' button to record each period."
            ))
        self.depreciation_line_ids.unlink()
        if self.method == 'linear':
            self._compute_linear()
        elif self.method == 'declining':
            self._compute_declining()

    def _compute_linear(self):
        """Straight-line depreciation method"""
        depreciable = self.original_value - self.salvage_value
        if depreciable <= 0 or self.useful_life <= 0:
            return

        period = int(self.method_period)
        monthly_amount = depreciable / self.useful_life
        period_amount = round(monthly_amount * period, 0)

        date = self.start_date
        lines_vals = []
        cumulative = 0.0
        seq = 1

        # Prorata: partial first period
        if self.prorata and date.day > 1 and period == 1:
            end_of_month = date + relativedelta(day=31)
            days_in_month = end_of_month.day
            days_remaining = days_in_month - date.day + 1
            first_amount = round(monthly_amount * days_remaining / days_in_month, 0)
            if first_amount > 0:
                cumulative += first_amount
                lines_vals.append({
                    'asset_id': self.id,
                    'sequence': seq,
                    'name': f'Depreciation period {seq}',
                    'depreciation_date': end_of_month,
                    'amount': first_amount,
                    'cumulative_amount': cumulative,
                    'remaining_value': depreciable - cumulative,
                })
                seq += 1
                date = date + relativedelta(months=1, day=1)
        elif self.prorata and period == 12 and (date.month > 1 or date.day > 1):
            # Yearly prorata: remaining months in first year
            months_remaining = 12 - date.month + 1
            first_amount = round(monthly_amount * months_remaining, 0)
            if 0 < first_amount < depreciable:
                dep_date = date.replace(month=12, day=31)
                cumulative += first_amount
                lines_vals.append({
                    'asset_id': self.id,
                    'sequence': seq,
                    'name': f'Depreciation year {seq}',
                    'depreciation_date': dep_date,
                    'amount': first_amount,
                    'cumulative_amount': cumulative,
                    'remaining_value': depreciable - cumulative,
                })
                seq += 1
                date = date.replace(year=date.year + 1, month=1, day=1)

        # Calculate total number of regular periods
        remaining_months = self.useful_life
        if self.prorata and lines_vals:
            # Subtract months covered by prorata period
            if period == 1 and date > self.start_date:
                remaining_months -= 1
            elif period == 12:
                months_used = 12 - self.start_date.month + 1
                remaining_months -= months_used
        total_periods = math.ceil(remaining_months / period)

        # Regular full periods
        for i in range(total_periods):
            if period == 1:
                dep_date = date + relativedelta(day=31)
            else:
                dep_date = date.replace(month=12, day=31)

            if i == total_periods - 1:
                # Last period absorbs rounding difference
                amount = round(depreciable - cumulative, 0)
            else:
                amount = period_amount
            if amount <= 0:
                break

            cumulative += amount
            lines_vals.append({
                'asset_id': self.id,
                'sequence': seq,
                'name': 'Depreciation {} {}'.format(
                    'period' if period == 1 else 'year', seq),
                'depreciation_date': dep_date,
                'amount': amount,
                'cumulative_amount': cumulative,
                'remaining_value': round(depreciable - cumulative, 0),
            })
            seq += 1
            date = date + relativedelta(months=period)

        self.env['asset.depreciation.line'].create(lines_vals)

    def _compute_declining(self):
        """Declining balance depreciation method with adjustment (TT45/2013)

        - Accelerated depreciation rate = Linear depreciation rate × Adjustment factor
        - Factor: ≤4 years → 1.5, 4-6 years → 2.0, >6 years → 2.5
        - When declining depreciation < straight-line depreciation: switch to straight-line
        """
        depreciable = self.original_value - self.salvage_value
        if depreciable <= 0 or self.useful_life <= 0:
            return

        useful_years = self.useful_life / 12.0
        normal_rate = 1.0 / useful_years

        if useful_years <= 4:
            factor = 1.5
        elif useful_years <= 6:
            factor = 2.0
        else:
            factor = 2.5

        declining_rate = normal_rate * factor
        period = int(self.method_period)

        # Compute at yearly level
        yearly_amounts = []
        remaining = depreciable
        total_years = math.ceil(useful_years)

        for y in range(total_years):
            if remaining <= 0:
                break
            years_left = total_years - y
            declining_amt = remaining * declining_rate
            straight_amt = remaining / years_left
            amount = round(max(declining_amt, straight_amt), 0)
            amount = min(amount, remaining)
            yearly_amounts.append(amount)
            remaining -= amount

        # Rounding adjustment
        total = sum(yearly_amounts)
        if total != depreciable and yearly_amounts:
            yearly_amounts[-1] += depreciable - total

        # Generate depreciation lines
        date = self.start_date
        lines_vals = []
        cumulative = 0.0
        seq = 1

        if period == 12:
            for yr_amt in yearly_amounts:
                dep_date = date.replace(month=12, day=31)
                cumulative += yr_amt
                lines_vals.append({
                    'asset_id': self.id,
                    'sequence': seq,
                    'name': f'Depreciation year {seq}',
                    'depreciation_date': dep_date,
                    'amount': yr_amt,
                    'cumulative_amount': cumulative,
                    'remaining_value': depreciable - cumulative,
                })
                seq += 1
                date = date + relativedelta(years=1)
        else:
            # Monthly: distribute each year's amount across 12 months
            for yr_amt in yearly_amounts:
                if cumulative >= depreciable:
                    break
                monthly = round(yr_amt / 12, 0)
                year_allocated = 0
                for m in range(12):
                    if cumulative >= depreciable:
                        break
                    dep_date = date + relativedelta(day=31)
                    if m == 11:
                        month_amt = yr_amt - year_allocated
                    else:
                        month_amt = monthly
                    month_amt = min(month_amt, round(depreciable - cumulative, 0))
                    if month_amt <= 0:
                        break
                    year_allocated += month_amt
                    cumulative += month_amt
                    lines_vals.append({
                        'asset_id': self.id,
                        'sequence': seq,
                        'name': f'Depreciation period {seq}',
                        'depreciation_date': dep_date,
                        'amount': month_amt,
                        'cumulative_amount': cumulative,
                        'remaining_value': round(depreciable - cumulative, 0),
                    })
                    seq += 1
                    date = date + relativedelta(months=1)

        # Final rounding
        if lines_vals:
            total = sum(l['amount'] for l in lines_vals)
            diff = depreciable - total
            if abs(diff) > 0:
                lines_vals[-1]['amount'] += diff
                lines_vals[-1]['cumulative_amount'] = depreciable
                lines_vals[-1]['remaining_value'] = 0

        self.env['asset.depreciation.line'].create(lines_vals)


class VnAssetDepreciationLine(models.Model):
    _name = 'asset.depreciation.line'
    _description = 'Fixed Asset Depreciation Line'
    _order = 'depreciation_date, sequence'

    asset_id = fields.Many2one('asset', string='Asset', required=True,
                               ondelete='cascade')
    sequence = fields.Integer('Number')
    name = fields.Char('Description', required=True)
    depreciation_date = fields.Date('Depreciation Date', required=True)
    amount = fields.Monetary('Period Depreciation')
    cumulative_amount = fields.Monetary('Accumulated Depreciation')
    remaining_value = fields.Monetary('Remaining Value')
    move_id = fields.Many2one('account.move', string='Journal Entry', readonly=True, copy=False)
    company_id = fields.Many2one(related='asset_id.company_id')
    currency_id = fields.Many2one(related='asset_id.currency_id')

    def action_create_move(self):
        """Create and post depreciation journal entry"""
        self.ensure_one()
        if self.move_id:
            raise UserError(_("This line has already been posted."))
        asset = self.asset_id
        move = self.env['account.move'].create({
            'journal_id': asset.journal_id.id,
            'date': self.depreciation_date,
            'ref': f'DEP {asset.code} period {self.sequence}',
            'move_type': 'entry',
            'line_ids': [
                (0, 0, {
                    'name': f'Depreciation Expense - {asset.name}',
                    'account_id': asset.expense_account_id.id,
                    'debit': self.amount,
                    'credit': 0,
                }),
                (0, 0, {
                    'name': f'Accumulated Depreciation - {asset.name}',
                    'account_id': asset.depreciation_account_id.id,
                    'debit': 0,
                    'credit': self.amount,
                }),
            ],
        })
        move.action_post()
        self.move_id = move.id
