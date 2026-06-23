{
    "name": "Full Accounting",
    "version": "19.0.6.0.0",
    "category": "Accounting/Accounting",
    "summary": "Financial Statements, Cash Book, Bank Book, Asset Management, Bank Reconciliation, and more for Odoo Community",
    "description": """
Accounting Kit for Odoo Community Edition
==================

An add-on that adds business accounting features to Odoo Community`s accounting module, including:

**Financial Reports:**
- Balance Sheet
- Profit & Loss Statement
- Trial Balance
- General Ledger
- Aged Receivables
- Aged Payables
- Partner Ledger
    """,
    "author": " Odoo Community Association (OCA), Maithanhduyan, Leonardo Gomez",
    "website": "",
    "license": "LGPL-3",
    "depends": [
        "account",
        "account_payment",
        "mail",
    ],
    "data": [
        "security/ir.model.access.csv",
        "data/asset_sequence.xml",
        "data/prepaid_expense_sequence.xml",
        "views/asset_views.xml",
        "views/prepaid_expense_views.xml",
        "views/lock_date_views.xml",
        "views/cash_bank_book_views.xml",
        "wizard/bank_statement_import_views.xml",
        "wizard/financial_report_wizard_views.xml",
        "views/general_journal_views.xml",
        "views/partner_ledger_views.xml",
        "views/bank_reconciliation_views.xml",
        "views/report_menus.xml",
        "views/financial_report_views.xml",
        "views/report_financial_pdf.xml",
    
    ],
    "assets": {
        "web.assets_backend": [
            "l10n_ec_accounting_kit/static/src/css/reports.css",
        ],
    },
    "installable": True,
    "application": False,
    "auto_install": False,
}
