import unittest

from library import (filter_files, folder_counts, split_query, inline_tags, related_tags, date_span,
                     time_field, numeric_field, match_tag_expression)


class TimeFields(unittest.TestCase):
    def test_period(self):
        self.assertIsNone(date_span('2025-02-29'))
        self.assertEqual(date_span('2024年2月'),('2024-02-01','2024-02-29'))
        self.assertEqual(date_span('2025年0月'),('2025-01-01','2025-12-31'))
        self.assertEqual(date_span('2025年12月0日'),('2025-12-01','2025-12-31'))
        self.assertEqual(date_span('2025-00-00'),('2025-01-01','2025-12-31'))
        self.assertEqual(time_field(dict(category='时间',name='2025年12月3日')),
                         ('2025-12-03','2025-12-03'))
        self.assertEqual(time_field(dict(category='时间',name='2025年0月')),
                         ('2025-01-01','2025-12-31'))
        tags = {i:dict(category='',name=name,aliases='') for i,name in enumerate(
            ['2024','2024年02月','2024-02-29','2024-01-30至2024-02-01','2024-03-01','非日期'])}
        rows = [dict(id=i,tags={i},missing=False) for i in tags]
        self.assertEqual(time_field(dict(category='时间/2024/02',name='29')),date_span('2024-02-29'))
        for value,expected in [('2024',[0,1,2,3,4]),('2024-02',[1,2,3]),('2024-02-29',[2])]:
            self.assertEqual([r['id'] for r in filter_files(rows,tags,period=date_span(value))],expected)


class TagSearch(unittest.TestCase):
    def setUp(self):
        self.tags = {
            1: dict(name='工作', category='', aliases=''),
            2: dict(name='通知', category='工作 / 公文', aliases='通告'),
            3: dict(name='工作组', category='', aliases=''),
            4: dict(name='归档', category='状态', aliases=''),
            5: dict(name='PDF', category='工作/资料', aliases=''),
        }
        self.rows = [dict(id=index,path='预算.txt',tags=frozenset(keys),note='tag:工作',missing=False)
                     for index,keys in enumerate([{1},{2},{3},{2,4},{5},set()])]

    def search(self, query, hits=None):
        return [row['id'] for row in filter_files(self.rows,self.tags,query=query,hits=hits)]

    def test_branch(self):
        self.assertEqual(self.search('tag:#工作'), [0,1,3,4])
        self.assertEqual(self.search('tag:工作/公文 -tag:归档 预算'), [1])
        self.assertEqual(self.search('tag:工作 tag:状态'), [3])
        self.assertEqual(self.search('tag:工作/资料/pdf'), [4])
        self.assertEqual(self.search('-tag:工作'), [2,5])

    def test_text_is_not_a_tag(self):
        self.assertEqual(split_query('tag:工作 细则')[0], ['细则'])
        self.assertEqual(self.search('tag:工作 细则', {1:set(),2:set()}), [1])
        self.assertEqual(self.search('通告'), [1,3])
        self.assertEqual(self.search('tag:通告'), [])

    def test_recursive_tag_groups_and_numbers(self):
        expression = dict(op='any',items=[
            dict(op='all',items=[dict(tags=[1]),dict(tags=[2,4])]),
            dict(op='all',items=[dict(tags=[3]),dict(op='none',tags=[4])])])
        self.assertTrue(match_tag_expression({1,2,4},expression))
        self.assertFalse(match_tag_expression({1,2},expression))
        tags = {
            10:dict(name='001',category='序号',aliases=''),
            11:dict(name='12',category='编号',aliases=''),
            12:dict(name='2026',category='时间',aliases='')}
        self.assertEqual(numeric_field(tags[10]),1)
        self.assertEqual(numeric_field(tags[11]),12)
        self.assertIsNone(numeric_field(tags[12]))
        rows = [dict(id=1,tags={10},missing=False),dict(id=2,tags={11},missing=False)]
        self.assertEqual([row['id'] for row in filter_files(rows,tags,numeric=(2,12))],[2])

    def test_inline(self):
        text = r'#工作/公文 #TODO #todo #2026 #一季度 foo#anchor /#section \#跳过 #待办-本周'
        self.assertEqual(list(inline_tags(text)), ['工作/公文','TODO','一季度','待办-本周'])

    def test_related(self):
        self.rows.append(dict(tags={2,3},missing=True))
        self.assertEqual(related_tags(self.rows,2,lambda:False), [(4,1)])
        self.assertEqual(related_tags(self.rows,2,lambda:True), [])

    def test_folder_counts_and_filter(self):
        rows = [
            dict(id=1, path='说明.txt', tags=frozenset(), note='', missing=False, kind='文档', modified=0),
            dict(id=2, path='专项债/2025/申报.docx', tags=frozenset({1}), note='', missing=False, kind='文档', modified=0),
            dict(id=3, path='专项债/台账/月报.xlsx', tags=frozenset({2}), note='', missing=False, kind='文档', modified=0),
            dict(id=4, path='专项债2/其他.pdf', tags=frozenset(), note='', missing=False, kind='文档', modified=0),
            dict(id=5, path='专项债/2025/失联.pdf', tags=frozenset(), note='', missing=True, kind='文档', modified=0),
        ]
        total, counts = folder_counts(rows)
        self.assertEqual(total, 4)
        self.assertEqual(counts['.'], 1)
        self.assertEqual(counts['专项债'], 2)
        self.assertEqual(counts['专项债/2025'], 1)
        self.assertEqual(counts['专项债/台账'], 1)
        self.assertEqual(counts['专项债2'], 1)
        self.assertEqual([r['id'] for r in filter_files(rows, self.tags, folder='.')], [1])
        self.assertEqual([r['id'] for r in filter_files(rows, self.tags, folder='专项债')], [2, 3])
        self.assertEqual([r['id'] for r in filter_files(rows, self.tags, folder='专项债/2025')], [2])
        self.assertEqual([r['id'] for r in filter_files(rows, self.tags, folder='专项债', selected={1})], [2])
