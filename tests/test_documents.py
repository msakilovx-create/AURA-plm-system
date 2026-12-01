import copy
import json
from pathlib import Path
import tempfile
import unittest

from aura.documents import (SECTIONS, export_html, paginate, physical_rows,
                            scheme_pages, specification_pages, specification_rows,
                            validate_specification)
from aura.model import new_assembly, new_part


class DocumentTests(unittest.TestCase):
    def assembly(self, count=3):
        root = new_assembly("Привод")
        root["designation"] = "АБВГ.301111.001"
        for i in range(count):
            part = new_part("Деталь " + str(i))
            part["designation"] = "АБВГ.301112." + str(i).zfill(3)
            part["navOrder"] = i
            part["qty"] = i + 1
            root["parts"].append(part)
        return root

    def test_immediate_composition_and_local_quantities(self):
        root = self.assembly()
        sub = self.assembly(2)
        sub["qty"] = 4
        root["assemblies"].append(sub)
        before = copy.deepcopy(root)
        rows = specification_rows(root)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["quantity"], "4")
        self.assertEqual(specification_rows(sub)[1]["quantity"], "2")
        self.assertEqual(root, before)

    def test_classification_does_not_treat_borrowed_parts_as_assemblies(self):
        root = self.assembly(1)
        root["parts"][0]["productType"] = "Заимствованное"
        self.assertEqual(specification_rows(root)[0]["section"], "Детали")

    def test_no_automatic_bch_for_missing_designation(self):
        root = self.assembly(1)
        root["parts"][0]["designation"] = ""
        self.assertEqual(specification_rows(root)[0]["format"], "")
        self.assertTrue(validate_specification(root))

    def test_overrides_json_and_position_conflict(self):
        root = self.assembly(2)
        for part in root["parts"]:
            part["specData"] = {"position": "1", "note": "Проверить"}
        root = json.loads(json.dumps(root))
        self.assertTrue(any("Повтор" in warning for warning in validate_specification(root)))
        self.assertEqual(specification_rows(root)[0]["note"], "Проверить")

    def test_long_rows_continue_without_repeating_quantity(self):
        root = self.assembly(1)
        root["parts"][0]["name"] = "Очень длинное наименование " * 30
        physical = physical_rows(root)
        records = [r for r in physical if "name" in r]
        self.assertGreater(len(records), 1)
        self.assertEqual(sum(bool(r.get("quantity")) for r in records), 1)
        self.assertEqual(sum(bool(r.get("position")) for r in records), 1)

    def test_pagination_no_orphan_section_and_all_records(self):
        rows = [{} for _ in range(28)] + [{"heading": "Детали"}, {"name": "A"}]
        pages = paginate(rows)
        self.assertNotIn("heading", pages[0][-1])
        self.assertEqual(pages[1][0]["heading"], "Детали")
        self.assertEqual(pages[1][1]["name"], "A")
        self.assertEqual(len(pages[0]), 29)
        self.assertEqual(len(pages[1]), 32)

    def test_print_pages_and_escaping(self):
        root = self.assembly(70)
        root["name"] = '<script>alert("x")</script>'
        with tempfile.TemporaryDirectory() as directory:
            path = export_html(root,"spec",Path(directory)/"spec.html")
            text = path.read_text(encoding="utf-8")
            self.assertIn("&lt;script&gt;", text)
            self.assertNotIn('<script>alert', text)
            self.assertIn("A4 portrait", text)
        self.assertGreater(len(specification_pages(root)), 1)
        pages=scheme_pages(root)
        self.assertEqual(sum(len(p.hits)-1 for p in pages),70)

    def test_purchased_assembly_not_expanded_in_scheme(self):
        root = self.assembly(8)
        root["productType"] = "Покупное"
        pages = scheme_pages(root)
        self.assertEqual(len(pages), 1)
        text = pages[0].svg()
        self.assertNotIn("Деталь 0", text)

    def test_all_geometry_stays_on_page(self):
        root = self.assembly(13)
        for page in specification_pages(root) + scheme_pages(root):
            for kind,args in page.shapes:
                if kind == "line":
                    x1,y1,x2,y2,_ = args
                    self.assertTrue(0 <= min(x1,x2) <= max(x1,x2) <= page.width)
                    self.assertTrue(0 <= min(y1,y2) <= max(y1,y2) <= page.height)

    def test_full_scheme_hierarchy_and_non_overlapping_blocks(self):
        root=self.assembly(2)
        sub=self.assembly(4)
        root['assemblies']=[sub]
        pages=scheme_pages(root)
        found={hit[-1] for page in pages for hit in page.hits}
        self.assertEqual(len(found),8)
        for page in pages:
            for i,(x,y,w,h,_iid) in enumerate(page.hits):
                for xx,yy,ww,hh,_other in page.hits[i+1:]:
                    self.assertFalse(x<xx+ww and xx<x+w and y<yy+hh and yy<y+h)

    def test_routes_have_no_duplicate_segments_or_block_intersections(self):
        root=self.assembly(2)
        sub=self.assembly(3)
        sub['assemblies']=[self.assembly(4)]
        root['assemblies']=[sub,self.assembly(3)]
        for page in scheme_pages(root):
            normalized=[tuple(sorted(((a,b),(c,d)))) for a,b,c,d in page.routes]
            self.assertEqual(len(normalized),len(set(normalized)))
            for x1,y1,x2,y2 in page.routes:
                self.assertTrue(x1==x2 or y1==y2)
                for x,y,w,h,_ in page.hits:
                    if x1==x2:
                        self.assertFalse(x<x1<x+w and max(min(y1,y2),y)<min(max(y1,y2),y+h))
                    else:
                        self.assertFalse(y<y1<y+h and max(min(x1,x2),x)<min(max(x1,x2),x+w))

    def test_arrowheads_follow_each_branch_towards_parent(self):
        root=self.assembly(3)
        sub=self.assembly(2)
        root['assemblies']=[sub]
        for page in scheme_pages(root):
            self.assertEqual(len(page.arrows),len(set(page.arrows)))
            for x,y,w,h,iid in page.hits[1:]:
                self.assertTrue(any(ay==y+h/2 and ax<x and (dx,dy)==(-1,0)
                                    for ax,ay,dx,dy in page.arrows))
            self.assertTrue(any((dx,dy)==(0,-1) for x,y,dx,dy in page.arrows))

    def test_long_branch_continuation_cannot_route_across_other_columns(self):
        root=self.assembly(0)
        sub=self.assembly(100)
        sub['parts'][1]['name']='Very long description '*25
        root['assemblies']=[sub,self.assembly(8)]
        pages=scheme_pages(root)
        self.assertEqual(len(pages),1)
        for page in pages:
            for x1,y1,x2,y2 in page.routes:
                for x,y,w,h,_ in page.hits:
                    if x1==x2:
                        self.assertFalse(x<x1<x+w and max(min(y1,y2),y)<min(max(y1,y2),y+h))
                    else:
                        self.assertFalse(y<y1<y+h and max(min(x1,x2),x)<min(max(x1,x2),x+w))

    def test_many_siblings_use_multiple_rows_on_one_sheet(self):
        root=self.assembly(70)
        pages=scheme_pages(root)
        self.assertEqual(len(pages),1)
        self.assertGreater(len({hit[1] for hit in pages[0].hits[1:]}),3)
        self.assertEqual(len(pages[0].hits),71)


if __name__ == "__main__":
    unittest.main()
