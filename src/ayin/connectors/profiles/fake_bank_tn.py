"""Profile matching ayin.generators.fake_bank's messy CSV output."""

from ayin.connectors.profiles.base import BankProfile

PROFILE = BankProfile(
    name="fake_bank_tn",
    delimiter=";",
    date_format="%d/%m/%Y",
    decimal_separator=",",
    encoding="utf-8",
    currency="TND",
    decimal_places=3,
    tz_offset="+01:00",
    date_column="Date",
    description_column="Libellé",
    amount_column="Montant",
    reference_column="Référence",
)
