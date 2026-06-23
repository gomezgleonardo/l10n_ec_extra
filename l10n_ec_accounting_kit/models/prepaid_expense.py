from odoo import models, fields, api, _
from odoo.exceptions import UserError
from odoo.models import Constraint
from dateutil.relativedelta import relativedelta


class VnPrepaidExpense(models.Model):
    _name = 'vn.prepaid.expense'
    _description = 'Prepaid Expense'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'code'

    _code_uniq = Constraint('UNIQUE (code, company_id)', 'Prepaid Expense code must be unique!')

    name = fields.Char('Expense Name', required=True, tracking=True)
    code = fields.Char('Code', readonly=True, copy=False, default='New')
    state = fields.Selection([
        ('draft', 'Draft'),
        ('open', 'Allocating'),
        ('done', 'Completed'),
    ], string='Status', default='draft', tracking=True, required=True)

    # Dates
    date = fields.Date('Recognition Date', required=True, default=fields.Date.today)
    start_date = fields.Date('Allocation Start Date', required=True,
                             default=fields.Date.today)

    # Values
    total_amount = fields.Monetary('Total Amount', required=True, tracking=True)
    allocation_months = fields.Integer('Allocation Months', required=True, default=12,
                                       help='Number of months for allocation')
    monthly_amount = fields.Monetary('Monthly Allocation Amount',
                                     compute='_compute_monthly_amount', store=True)
    allocated_amount = fields.Monetary('Allocated Amount',
                                       compute='_compute_amounts', store=True)
    remaining_amount = fields.Monetary('Remaining Amount',
                                       compute='_compute_amounts', store=True)

    # Accounts
    journal_id = fields.Many2one('account.journal', string='Journal',
                                 domain=[('type', '=', 'general')], required=True)
    prepaid_account_id = fields.Many2one('account.account', string='Prepaid Expense Account (242)',
                                         required=True,
                                         help='Account 242 - Prepaid Expense')
    expense_account_id = fields.Many2one('account.account', string='Expense Account (6xx)',
                                         required=True,
                                         help='Expense account for allocation')

    # Relations
    partner_id = fields.Many2one('res.partner', string='Vendor')
    invoice_id = fields.Many2one('account.move', string='Original Invoice',
                                 domain=[('move_type', 'in', ('in_invoice', 'in_receipt'))])
    department = fields.Char('Department')
    note = fields.Html('Notes')
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company,
                                 required=True)
    currency_id = fields.Many2one('res.currency', related='company_id.currency_id')

    # Lines
    line_ids = fields.One2many('vn.prepaid.expense.line', 'prepaid_id',
                               string='Allocation Schedule')
    line_count = fields.Integer(compute='_compute_line_counts')
    posted_count = fields.Integer(compute='_compute_line_counts')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('code', 'New') == 'New':
                vals['code'] = self.env['ir.sequence'].next_by_code('vn.prepaid.expense') or 'New'
        return super().create(vals_list)

    @api.depends('total_amount', 'allocation_months')
    def _compute_monthly_amount(self):
        for rec in self:
            if rec.allocation_months > 0:
                rec.monthly_amount = rec.total_amount / rec.allocation_months
            else:
                rec.monthly_amount = 0

    @api.depends('line_ids.amount', 'line_ids.move_id')
    def _compute_amounts(self):
        for rec in self:
            posted = rec.line_ids.filtered(lambda l: l.move_id)
            rec.allocated_amount = sum(posted.mapped('amount'))
            rec.remaining_amount = rec.total_amount - rec.allocated_amount

    @api.depends('line_ids', 'line_ids.move_id')
    def _compute_line_counts(self):
        for rec in self:
            rec.line_count = len(rec.line_ids)
            rec.posted_count = len(rec.line_ids.filtered(lambda l: l.move_id))

    def action_confirm(self):
        """Confirm and generate allocation schedule."""
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_("Only Draft prepaid expenses can be confirmed."))
            if rec.total_amount <= 0:
                raise UserError(_("Total amount must be greater than 0."))
            if rec.allocation_months <= 0:
                raise UserError(_("Allocation months must be greater than 0."))
            rec.compute_allocation_schedule()
            rec.state = 'open'

    def compute_allocation_schedule(self):
        """Generate monthly allocation lines."""
        self.ensure_one()
        self.line_ids.filtered(lambda l: not l.move_id).unlink()

        monthly = self.total_amount / self.allocation_months
        remaining = self.total_amount
        lines = []

        for i in range(self.allocation_months):
            alloc_date = self.start_date + relativedelta(months=i)
            # Last month: allocate remaining to avoid rounding errors
            if i == self.allocation_months - 1:
                amount = remaining
            else:
                amount = round(monthly, 0)
                remaining -= amount

            lines.append({
                'prepaid_id': self.id,
                'sequence': i + 1,
                'name': f'Allocation for month {alloc_date.month:02d}/{alloc_date.year}',
                'allocation_date': alloc_date,
                'amount': amount,
            })

        self.env['vn.prepaid.expense.line'].create(lines)

    def action_post_allocation(self):
        """Post all due allocation entries."""
        today = fields.Date.today()
        for rec in self:
            due_lines = rec.line_ids.filtered(
                lambda l: not l.move_id and l.allocation_date <= today
            )
            for line in due_lines:
                line.action_create_move()
            if all(l.move_id for l in rec.line_ids):
                rec.state = 'done'

    def action_set_to_draft(self):
        for rec in self:
            if any(l.move_id for l in rec.line_ids):
                raise UserError(_("Cannot revert to Draft when allocation entries have been posted."))
            rec.line_ids.unlink()
            rec.state = 'draft'


class VnPrepaidExpenseLine(models.Model):
    _name = 'vn.prepaid.expense.line'
    _description = 'Prepaid Expense Allocation Line'
    _order = 'sequence'

    prepaid_id = fields.Many2one('vn.prepaid.expense', string='Prepaid Expense',
                                 ondelete='cascade', required=True)
    sequence = fields.Integer('Sequence')
    name = fields.Char('Description')
    allocation_date = fields.Date('Allocation Date', required=True)
    amount = fields.Monetary('Allocation Amount')
    cumulative_amount = fields.Monetary('Cumulative Allocation',
                                        compute='_compute_cumulative', store=True)
    remaining_value = fields.Monetary('Remaining Value',
                                      compute='_compute_cumulative', store=True)
    move_id = fields.Many2one('account.move', string='Entry', readonly=True)
    currency_id = fields.Many2one('res.currency', related='prepaid_id.currency_id')

    @api.depends('prepaid_id.line_ids', 'prepaid_id.line_ids.amount', 'sequence')
    def _compute_cumulative(self):
        for line in self:
            prev_lines = line.prepaid_id.line_ids.filtered(
                lambda l: l.sequence <= line.sequence
            )
            line.cumulative_amount = sum(prev_lines.mapped('amount'))
            line.remaining_value = line.prepaid_id.total_amount - line.cumulative_amount

    def action_create_move(self):
        """Create and post journal entry for this allocation line."""
        self.ensure_one()
        if self.move_id:
            raise UserError(_("Allocation entry has already been created."))

        prepaid = self.prepaid_id
        move_vals = {
            'journal_id': prepaid.journal_id.id,
            'date': self.allocation_date,
            'ref': f'Allocate prepaid {prepaid.code}',
            'line_ids': [
                (0, 0, {
                    'name': self.name,
                    'account_id': prepaid.expense_account_id.id,
                    'debit': self.amount,
                    'credit': 0,
                }),
                (0, 0, {
                    'name': self.name,
                    'account_id': prepaid.prepaid_account_id.id,
                    'debit': 0,
                    'credit': self.amount,
                }),
            ],
        }
        move = self.env['account.move'].create(move_vals)
        move.action_post()
        self.move_id = move.id

        # Check if all lines are posted
        if all(l.move_id for l in prepaid.line_ids):
            prepaid.state = 'done'
