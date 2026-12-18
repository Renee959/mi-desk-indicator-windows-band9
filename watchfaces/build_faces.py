"""Generate the three Band 9 status faces using miband9-face-packer and Pillow."""
import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from PIL import Image, ImageDraw, ImageFont

FACES = (
    ('working', '167219941', 'Codex Working', 'WORKING', '#FFC449'),
    ('attention', '167219942', 'Codex Waiting', 'APPROVAL', '#FF5E62'),
    ('idle', '167219943', 'Codex Ready', 'READY', '#5BE299'),
)

def build_screen(path, name, label, accent, dim=False):
    images = path / 'images'
    images.mkdir(parents=True)
    image = Image.new('RGBA', (192, 490), '#05070A' if not dim else '#000000')
    draw = ImageDraw.Draw(image)
    draw.text((96, 118), 'CODEX', font=ImageFont.load_default(size=22), fill='#adb6c0', anchor='mm')
    draw.rounded_rectangle((32, 165, 160, 293), radius=26, outline=accent, width=4)
    size = 19 if dim else 29
    draw.ellipse((96-size, 229-size, 96+size, 229+size), fill=accent)
    draw.text((96, 334), label, font=ImageFont.load_default(size=19), fill=accent, anchor='mm')
    draw.text((96, 405), ':', font=ImageFont.load_default(size=31), fill='#e5e5e5', anchor='mm')
    image.save(images / 'base.png')
    preview = image.copy()
    root = ET.Element('FaceProject', DeviceType='366')
    screen = ET.SubElement(root, 'Screen', Title=name, Bitmap='preview.png')
    ET.SubElement(screen, 'Widget', Shape='30', Name='background', Bitmap='base.png',
                  X='0', Y='0', Width='192', Height='490', Alpha='255', Visible_Src='0')
    glyphs = []
    for value in list('0123456789') + ['-']:
        glyph = Image.new('RGBA', (20, 40))
        ImageDraw.Draw(glyph).text((10, 20), value, font=ImageFont.load_default(size=29),
                                   fill='#e5e5e5', anchor='mm')
        glyph_name = f'digit-{len(glyphs)}.png'
        glyph.save(images/glyph_name)
        glyphs.append(glyph_name)
    for title, source, x, demo in (('hours','0811',50,'12'), ('minutes','1011',102,'34')):
        ET.SubElement(screen, 'Widget', Shape='32', Name=title, X=str(x), Y='385', Width='40', Height='40',
                      Alpha='255', Visible_Src='0', BitmapList='|'.join(glyphs), Value_Src=source,
                      Digits='2', Alignment='0', Blanking='0', Spacing='0')
        for index, value in enumerate(demo):
            with Image.open(images/glyphs[int(value)]) as glyph:
                preview.alpha_composite(glyph,(x+index*20,385))
    preview.save(images/'preview.png')
    ET.ElementTree(root).write(path/'face.fprj', encoding='utf-8', xml_declaration=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packer', type=Path, help='Path to a miband9-face-packer checkout')
    args = parser.parse_args()
    sys.path.insert(0, str(args.packer.resolve()))
    from pack_face import compile_project
    output = Path(__file__).resolve().parent
    with TemporaryDirectory() as scratch:
        for key, face_id, name, label, color in FACES:
            path = Path(scratch)/key
            build_screen(path, name, label, color)
            build_screen(path/'AOD', name, label, color, dim=True)
            data = compile_project(path/'face.fprj', face_id)
            (output/f'{key}.face').write_bytes(data)
            print(f'{name}: {len(data)} bytes')

if __name__ == '__main__':
    main()
