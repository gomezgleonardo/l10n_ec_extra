from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    fiscalyear_lock_date = fields.Date(
        related="company_id.fiscalyear_lock_date",
        readonly=False,
        string="Khóa sổ cho tất cả",
    )
    tax_lock_date = fields.Date(
        related="company_id.tax_lock_date",
        readonly=False,
        string="Khóa sổ thuế",
    )
