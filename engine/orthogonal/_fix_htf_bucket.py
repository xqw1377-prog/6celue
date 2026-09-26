from pathlib import Path
p = Path(r"C:\Users\xqw13\6celue_v5\engine\htf_structure.py")
t = p.read_text(encoding="utf-8")
old = '''    def _bucket_4h_valid(self, key: int | None, opens: list[int]) -> bool:
        """A synthesized 4h bar is invalid if any 3m hole exists in its interval."""
        if key is None:
            return False
        have = {int(t) for t in opens if int(t or 0) > 0}
        if not have:
            return False
        start = int(key) * TF_4H_MS
        expected = [start + i * 180_000 for i in range(80)]
        if any(t % 180_000 == 0 for t in have):
            return all(o in have for o in expected)
        return False
'''
new = '''    def _bucket_4h_valid(self, key: int | None, opens: list[int]) -> bool:
        """A synthesized 4h bar is invalid if any 3m hole exists in its interval."""
        if key is None:
            return False
        have_list = sorted(int(t) for t in opens if int(t or 0) > 0)
        have = set(have_list)
        if not have_list:
            return False
        aligned = all(t % 180_000 == 0 for t in have_list)
        if aligned:
            start = int(key) * TF_4H_MS
            expected = [start + i * 180_000 for i in range(80)]
            return all(o in have for o in expected)
        for i in range(1, len(have_list)):
            if have_list[i] - have_list[i - 1] > 180_000:
                return False
        return len(have_list) >= 2
'''
if old not in t:
    raise SystemExit("htf pattern missing")
p.write_text(t.replace(old, new, 1), encoding="utf-8")
print("htf bucket ok")
