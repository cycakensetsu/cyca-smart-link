"""Bundled visual settings only. No remote image, code or arbitrary CSS input."""
import json
from pathlib import Path
import re

HERE=Path(__file__).parent


def load_theme():
    data=json.loads((HERE/'guide_theme.json').read_text())
    for key in ('accent','bubble','text'):
        if not re.fullmatch(r'#[0-9a-fA-F]{6}',str(data.get(key,''))):raise ValueError('案内役の色を確認してください。')
    asset=data.get('character','')
    if not re.fullmatch(r'[A-Za-z0-9_-]+\.(svg|png)',asset) or not (HERE/'assets'/asset).is_file():
        raise ValueError('案内役の画像を確認してください。')
    if not isinstance(data.get('name'),str) or len(data['name'])>40:raise ValueError('案内役の名前を確認してください。')
    for message in data['messages'].values():
        if (not isinstance(message,str) or len(message)>180
            or re.search(r'[{}]',message.replace('{total:,}',''))):raise ValueError('案内文を確認してください。')
    return data


def line(key,**values):
    return load_theme()['messages'][key].format(**values)


def product_name(variant='saika'):
    if variant not in ('saika','partner'):raise ValueError('表示する版を確認してください。')
    name=load_theme()['products'][variant]
    if not isinstance(name,str) or not name.strip() or len(name)>60:raise ValueError('表示名を確認してください。')
    return name
