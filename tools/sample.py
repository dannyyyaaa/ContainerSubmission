from pathlib import Path
import json
from openpyxl import Workbook

def code(i):
    s = f"ABCU{i:06d}"
    values = [10, 12, 13, 32] + list(map(int, s[4:]))
    return s + str(sum(a*b for a,b in zip(values,[1,2,4,8,16,32,64,128,256,512])) % 11 % 10)

def main():
    out = Path(__file__).resolve().parents[1] / "fixtures"
    out.mkdir(exist_ok=True)
    for name,n in [('demo',8),('large',1000)]:
        rows = ['CSQU3054383'] + [code(i) for i in range(1,n)]
        expected = ['OK']*n
        if n == 8:
            rows += ['CSQU3054384','csqu 305438-3']
            expected += ['CHECK_DIGIT','DUPLICATE']
            (out/'expected.json').write_text(json.dumps(dict(enumerate(expected,2)),indent=2),encoding='utf8')
        w = Workbook()
        s = w.active
        s.title = 'Реестр'
        s.append(['Номер','Тип'])
        for x in rows:
            s.append([x,'40HC'])
        s.column_dimensions['A'].width = 23
        s.freeze_panes = 'A2'
        w.save(out/(name+'.xlsx'))
if __name__ == '__main__':
    main()