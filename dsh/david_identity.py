"""David's public names and the server-owned standing communication grant."""
import os
import re

DAVID_NAMES = ('张大飞', '大飞', 'david.zhang', 'david zhang', 'david')


def autonomy_enabled():
    """Return the explicit deployment grant; malformed settings fail closed."""
    value = os.getenv('SOAI_DAVID_AUTONOMY', 'off').strip().lower()
    if value not in ('on', 'off'):
        raise ValueError('SOAI_DAVID_AUTONOMY must be on or off')
    return value == 'on'


def addresses_david(text, bot_name=''):
    """Recognize direct salutations, not incidental names, email addresses or business authority."""
    if not isinstance(text, str):
        return False
    names = set(DAVID_NAMES)
    if isinstance(bot_name, str) and bot_name.strip():
        names.add(bot_name.strip().casefold())
    aliases = '|'.join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    # @names must stand alone; an address such as david.zhang@example.com is not a salutation.
    at_name = rf'(?<![\w.@])@(?:{aliases})(?=$|[\s，,：:！!？?。]|[你您请帮把先查跟看处])'
    salutation = rf'^\s*(?:{aliases})(?=$|[\s，,：:！!？?。]|[你您请帮把先查跟看处])'
    return bool(re.search(at_name, text, re.IGNORECASE) or re.search(salutation, text, re.IGNORECASE))
