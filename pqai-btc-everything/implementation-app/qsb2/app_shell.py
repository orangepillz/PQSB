"""Shared application chrome for software and hardware wallet modes."""
from html import escape
from pathlib import Path
from urllib.parse import urlencode

ASSETS = Path(__file__).with_name('coldcard') / 'assets'


def render_shell(page, mode, software_token=None, hardware_token=None):
    notices = {
        'software': 'Software wallet · Experimental. Wallet secrets are stored in plaintext on this computer.',
        'hardware': 'Hardware wallet · Watch-only. Keys and signing stay on your device.',
    }
    header = (ASSETS / 'app-header.html').read_text().replace('__MODE_NOTICE__', notices[mode])
    links = []
    for name, label, token in [('software', 'Software wallet', software_token),
                               ('hardware', 'Hardware wallet', hardware_token)]:
        if token is None:
            continue  # standalone capability-only test servers have no peer mode
        href = '/' + name + '?' + urlencode({'t': token, **({'view':'build'} if name=='software' else {})})
        current = ' aria-current="page"' if name == mode else ''
        links.append(f'<a href="{escape(href, quote=True)}"{current}>{label}</a>')
    nav = '<nav class="wallet-modes" aria-label="Wallet mode">' + ''.join(links) + '</nav>'
    page = page.replace('__APP_HEADER__', header).replace('__MODE_NAV__', nav)
    for view in ('explore', 'learn'):
        endpoint = 'explorer' if view == 'explore' else 'explainer'
        href = '/hardware/' + endpoint + '?' + urlencode({'t': hardware_token or ''})
        page = page.replace('__'+view.upper()+'_URL__', escape(href, quote=True))
    return page
