"""Read public credits from IAS declarations after load_side verifies member digests."""
import json
import unicodedata
from urllib.parse import urlsplit

from .archive_metadata import read_limited


def credit(name, homepage):
    if not isinstance(name, str) or not isinstance(homepage, str):
        raise ValueError('作者名或主页格式错误')
    if len(name) > 160 or len(homepage) > 2048 or any(unicodedata.category(c) in ('Cc','Cs') for c in name+homepage):
        raise ValueError('作者名或主页含无效字符，或超出长度限制')
    name, homepage = name.strip(), homepage.strip()
    if homepage:
        url = urlsplit(homepage)
        if url.scheme not in ('https', 'http') or not url.hostname or url.username is not None or url.password is not None:
            raise ValueError('作者主页地址无效')
    if not name:
        raise ValueError('作者名为空')
    return {'name': name, 'homepage': homepage}


def read_credits(side, meta):
    declarations = {n for n in side.namelist() if n.endswith('.hd2author')}
    authors = []
    for member in meta['members']:
        rows = member['files']
        matches = [r['path'] for r in rows if r['path'].endswith('.hd2author')]
        if not matches:
            continue
        path = 'HD2IndependentRig/{}.{}.hd2author'.format(member['project'], member['archive'])
        if matches != [path] or path not in declarations:
            raise ValueError('作者声明与成员不匹配：'+path)
        envelope = read_limited(side, path, 33192)
        if len(envelope) < 425:
            raise ValueError('作者声明与成员不匹配：'+path)
        declarations.remove(path)
        from ..author_credit import read_declaration
        info = read_declaration(envelope)
        if (info.get('schema'),info.get('project_id'),info.get('archive_name')) != (
                'HD2AuthorDeclaration1',member['project'],member['archive']):
            raise ValueError('作者声明与项目或归档不匹配：'+path)
        declared = [('HD2IndependentRig/'+r['path'],r['sha256'].lower()) for r in info['files']]
        actual = [(r['path'],r['sha256'].lower()) for r in rows if r['path'] != path]
        if sorted(actual) != sorted(declared):
            raise ValueError('作者声明与配套文件摘要不匹配：'+path)
        author = credit(info['name'],info.get('homepage') or '')
        if author not in authors:
            authors.append(author)
    if declarations:
        raise ValueError('IAS 包含未归属的作者声明')
    if not authors and 'mod_info.json' in side.namelist():
        info = json.loads(read_limited(side, 'mod_info.json', 16384))
        if info.get('schema') == 'HD2ModInfo1' and info.get('author'):
            authors.append(credit(info['author'],info.get('homepage') or ''))
    return authors
