"""Read the configured native provider's account availability without issuing a model request."""
from decimal import Decimal, InvalidOperation
import os
import re
import time
from urllib.parse import urlparse

import requests


class ModelQuotaUnavailable(RuntimeError):
    """The native provider cannot generate until its account availability is restored."""

    def __init__(self):
        super().__init__('dsh request failed: QUOTA')


def run(request):
    """Only the official DeepSeek account endpoint can release a native quota pause."""
    base = request.get('base_url')
    model = request.get('model')
    result = {'provider': 'deepseek-official', 'base_url': '', 'model': '',
              'checked_at': int(time.time() * 1000), 'verified': False, 'is_available': None}
    if not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9._:-]{1,200}', model):
        return {**result, 'reason': 'invalid_model_config'}
    result['model'] = model
    try:
        target = urlparse(base) if isinstance(base, str) else None
        official = (target and target.scheme == 'https' and target.hostname == 'api.deepseek.com'
                    and target.port in (None, 443) and not target.username and not target.password
                    and target.path.rstrip('/') in ('', '/v1', '/anthropic', '/anthropic/v1') and not target.query and not target.fragment)
    except ValueError:
        official = False
    if not official:
        return {**result, 'reason': 'unsupported_provider'}
    result['base_url'] = base.rstrip('/')
    # The native adapter reads this key only; the legacy DEEPSEEK_KEY fallback is a different account.
    key = os.getenv('DEEPSEEK_API_KEY', '').strip()
    if not key:
        return {**result, 'reason': 'missing_credential'}
    try:
        response = requests.get('https://api.deepseek.com/user/balance',
            headers={'Authorization': 'Bearer ' + key}, timeout=(5, 15), allow_redirects=False)
    except requests.RequestException:
        return {**result, 'checked_at': int(time.time() * 1000), 'reason': 'transport_unavailable'}
    result['checked_at'] = int(time.time() * 1000)
    if response.status_code != 200:
        return {**result, 'reason': 'http_' + str(response.status_code)}
    try:
        value = response.json()
        if not isinstance(value, dict) or type(value.get('is_available')) is not bool:
            raise ValueError('availability')
        rows = value.get('balance_infos')
        if not isinstance(rows, list) or not 1 <= len(rows) <= 2:
            raise ValueError('balances')
        balances, currencies = [], set()
        for row in rows:
            if not isinstance(row, dict) or row.get('currency') not in ('CNY', 'USD') or row['currency'] in currencies:
                raise ValueError('currency')
            currencies.add(row['currency'])
            balance = {'currency': row['currency']}
            for name in ('total_balance', 'granted_balance', 'topped_up_balance'):
                number = row.get(name)
                if not isinstance(number, str) or not 1 <= len(number) <= 80 or not Decimal(number).is_finite():
                    raise ValueError('amount')
                balance[name] = str(Decimal(number))
            balances.append(balance)
    except (ValueError, InvalidOperation):
        return {**result, 'reason': 'invalid_response'}
    return {**result, 'verified': True, 'is_available': value['is_available'], 'balance_infos': balances}
