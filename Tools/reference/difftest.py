#!/usr/bin/env python3
"""Differential test: recompiled engine (cvsay) vs. the original ARM code under Unicorn (vemu.py).

Every case must produce byte-identical 16-bit PCM.

usage: CV_GEN=ios5 difftest.py [--quick] [path/to/cvsay]

$CV_GEN picks the generation (ios4 by default); the samples are limited to the voices
that generation shipped.
"""
import concurrent.futures as cf
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import samples  # noqa: E402
import vemu  # noqa: E402

EXTRA = [
    ('en-US', 'On 03/14/2015 at 9:26 PM, Dr. Smith paid $1,234.56 (approx. 12% off) for 3 items, call 1-800-555-0199 or email john.doe@me.com.'),
    ('en-US', 'The URL is https://www.apple.com/iphone?id=42&ref=news. Version 4.0.1 shipped in Q2 2010. 1st, 2nd, 3rd, 21st, 101st.'),
    ('en-US', 'VoiceOver: button, dimmed. Heading level 2. 5 of 12. Double-tap to open.'),
    ('en-US', 'I read the book yesterday; now I will read it again. They lead the lead pipe. 3.14159265358979 and -0.000001.'),
    ('en-US', ' '.join(['This is a long paragraph intended to test buffering across many internal output buffers.'] * 8)),
    ('en-GB', 'The 3rd of April, £45.99, 10 Downing St, London SW1A 2AA. Colour, favourite, aluminium.'),
    ('de-DE', 'Am 3. Oktober 1990 kostete es 12,50 €, Straße, Größe und 1.234.567 Einwohner.'),
    ('fr-FR', "Le 14 juillet 1789, 3,5 % d'augmentation; M. Dupont habite au 21 rue de l'Église."),
    ('ja-JP', '2010年6月24日にiPhone 4が発売されました。価格は¥46,080です。'),
    ('zh-CN', '2010年6月24日，苹果公司发布了iPhone 4，售价为4999元。'),
    ('ru-RU', '24 июня 2010 года вышел iPhone 4 по цене 29 990 рублей.'),
    ('ko-KR', '2010년 6월 24일에 아이폰 4가 출시되었습니다.'),
    ('th-TH', 'วันที่ 24 มิถุนายน 2553 ราคา 25,900 บาท'),
    ('en-US', '12345678901234567890 0.5 1/2 3/4 10:30 2:05:59 100km/h 25°C 98.6°F'),
]


def run(case):
    k, (lang, text), cvsay = case
    out = f'/tmp/cv_difftest_{os.getpid()}_{k}.wav'
    env = dict(os.environ, CVSAY_GEN=vemu.GEN)
    subprocess.run([cvsay, vemu.VOICED, vemu.TTS, lang, text, out], capture_output=True, env=env)
    native = open(out, 'rb').read()[44:]
    os.remove(out)
    import io, contextlib
    with contextlib.redirect_stderr(io.StringIO()):
        emu = vemu.synth(lang, text, None)
    ref = bytes(emu.out_pcm)
    return k, lang, native == ref, len(ref) / 2 / (emu.sample_rate or 16000)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    cvsay = args[0] if args else os.path.join(vemu.REPO, 'build', 'engine-host', 'cvsay')
    have = set(os.listdir(vemu.TTS))
    cases = [c for c in sorted(samples.SAMPLES.items()) if c[0] in have]
    if '--quick' not in sys.argv:
        cases += [c for c in EXTRA if c[0] in have]
    failures = 0
    with cf.ProcessPoolExecutor(max(1, (os.cpu_count() or 2) - 1)) as ex:
        for k, lang, same, dur in sorted(ex.map(run, [(i, c, cvsay) for i, c in enumerate(cases)])):
            failures += not same
            print(f'{"MATCH" if same else "DIFF "} {lang} {dur:6.2f}s')
    print(f'{len(cases) - failures}/{len(cases)} byte-identical')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
