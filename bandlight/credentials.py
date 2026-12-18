"""Read only the auth key from a local Mi Fitness ZIP; never log it."""
from pathlib import PurePosixPath
import re
from zipfile import ZipFile

def read_key(path):
    pattern = re.compile(rb'\bencryptKey[\\"\s:=]{1,24}(?:0x)?([0-9a-f]{32})(?![0-9a-z])', re.I)
    with ZipFile(path) as archive:
        groups = [[], []]
        for entry in archive.infolist():
            stem, ext, suffix = PurePosixPath(entry.filename).name.lower().partition('.log')
            if not entry.is_dir() and stem in {'xiaomifit.main', 'xiaomifit.device', 'transfer.device'} and ext:
                groups[bool(suffix)].append(entry)
        for entries in groups:
            if sum(e.file_size for e in entries) > 64 * 1024**2:
                raise ValueError('日志记录超过 64 MiB，请重新导出')
            keys = {m.group(1).lower() for e in entries for m in pattern.finditer(archive.read(e))}
            if len(keys) == 1:
                return bytes.fromhex(keys.pop().decode('ascii'))
            if keys:
                raise ValueError('日志存在多个配对密钥，请同步目标手环后重新导出')
    raise ValueError('未在支持的日志记录中找到配对密钥')
