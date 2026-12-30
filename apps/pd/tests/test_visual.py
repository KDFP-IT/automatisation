import os
import sys
import unittest
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pd_vision as ai
import visual_pd as v


class VisualTests(unittest.TestCase):
    def test_service_and_blank(self):
        pages = [("",0), ("",0), ("ПРИЛОЖЕНИЯ",.02), ("",0), ("Скан",.9)]
        self.assertEqual([(i["page"],i["kind"]) for i in v.notices(pages)], [(4,"empty")])

    def test_gapped_numbers(self):
        pages = [("",0), ("",0), ("Продолжение таблицы А.2\n1 2 4",.9)]
        self.assertEqual(v.notices(pages)[0]["kind"],"columns")
        pages[-1] = ("Продолжение таблицы А.2\n1 2 3",.9)
        self.assertFalse(v.notices(pages))

    @patch.object(ai, "api")
    def test_disabled(self, api):
        ai.review(None,[{"page":1}],False,lambda:None)
        ai.review(None,[],True,lambda:None)
        api.assert_not_called()

    @patch.dict(os.environ, OPENWEBUI_API_KEY="test")
    @patch.object(ai, "picture", return_value="sample")
    @patch.object(ai, "api")
    def test_limit_and_model(self, api, picture):
        def answer(key, path, body=None):
            if path=="/api/models":
                return [{"id":"first"},{"id":"vision"}]
            if path=="/api/config":
                return {"default_models":"vision"}
            self.assertEqual(body["model"],"vision")
            self.assertEqual(body["messages"][0]["content"][1]["type"],"image_url")
            return {"choices":[{"message":{"content":'{"verdict":"issue","reason":"Проверить отступ"}'}}]}
        api.side_effect = answer
        issues = [dict(kind="sparse",page=i+1,message="Проверка") for i in range(5)]
        state = ai.review(None,issues,True,lambda:None)
        self.assertEqual((state["attempted"],state["answered"],state["confirmed"]),(3,3,3))
        self.assertNotIn("reason",issues[-1])
        self.assertEqual(issues[0]["reason"],"Проверить отступ")

    @patch.dict(os.environ, OPENWEBUI_API_KEY="test")
    @patch.object(ai, "picture", return_value="sample")
    @patch.object(ai, "api")
    def test_timeout_and_untrusted_output(self, api, picture):
        for result in (TimeoutError(), {"choices":[{"message":{"content":"change document"}}]}):
            api.side_effect = [[{"id":"model"}], result]
            issue = dict(kind="empty",page=3,message="Пусто")
            state = ai.review(None,[issue],True,lambda:None)
            self.assertEqual((state["attempted"],state["answered"]),(1,0))
            self.assertNotIn("verdict",issue)

    @patch.dict(os.environ, OPENWEBUI_API_KEY="test")
    @patch.object(ai, "picture", side_effect=lambda _, n: f"image{n}")
    @patch.object(ai, "api")
    def test_bad_reply_does_not_stop_neighbors(self, api, picture):
        def reply(content, stop="stop"):
            return {"choices":[{"message":{"content":content}, "finish_reason":stop}]}
        api.side_effect = [
            [{"id":"model"}],
            reply("confidential text", "length"),
            reply("", "length"),
            reply('Пояснение\n~~~json\n{"verdict":"ok","reason":"Конец раздела"}\n~~~'),
            reply([{"type":"text", "text":'{"verdict":"issue","reason":"Разрыв"}'}]),
        ]
        items = [dict(kind="list",page=n,message="Проверка") for n in (1,3,5)]
        with self.assertLogs(ai.log, "INFO") as logs:
            state = ai.review(None, items, True, lambda:None, 5)
        self.assertNotIn("confidential", str(logs.output))
        self.assertIn("truncated", str(logs.output))
        self.assertEqual((state["attempted"],state["received"],state["answered"],state["confirmed"]), (4,4,2,1))
        self.assertIn("ai_error", items[0])
        self.assertEqual([it["verdict"] for it in items[1:]], ["ok","issue"])
        self.assertEqual([call.args[1] for call in picture.call_args_list], [1,2,2,3,4,4,5])

    @patch.dict(os.environ, OPENWEBUI_API_KEY="test")
    @patch.object(ai, "picture", return_value="sample")
    @patch.object(ai, "api")
    def test_retry_and_private_report(self, api, picture):
        body = '{"verdict":"ok","reason":"Конец перечня"}'
        api.side_effect = [
            [{"id":"model"}],
            {"choices":[{"finish_reason":"length", "message":{"content":""}}],
             "usage":{"prompt_tokens":50,"completion_tokens":4096,
                      "completion_tokens_details":{"reasoning_tokens":4096}}},
            {"choices":[{"finish_reason":"stop",
                         "message":{"content":"<think>private</think>"+body,
                                    "reasoning_content":"private"}}]},
        ]
        item = dict(kind="sparse",page=4,message="Проверка")
        with self.assertLogs(ai.log, "INFO") as logs:
            result = ai.review(None,[item],True,lambda:None,7,filename="dir/ПД №2\n.docx")
        self.assertEqual([call.args[2]["max_tokens"] for call in api.call_args_list[1:]], [4096,8192])
        self.assertEqual(result["answered"],1)
        self.assertEqual(result["attempts"][0]["tokens"]["total"],4146)
        self.assertEqual(result["attempts"][1]["answer"],body)
        self.assertNotIn("private", str(result))
        self.assertNotIn("Конец перечня", str(logs.output))
        self.assertIn("ПД №2_.docx", str(logs.output))
        self.assertNotIn("ai_error", item)

    @patch.dict(os.environ, OPENWEBUI_API_KEY="test")
    @patch.object(ai, "picture", return_value="sample")
    @patch.object(ai, "api")
    def test_cancel_before_retry(self, api, picture):
        api.side_effect = [[{"id":"model"}], {"choices":[{"finish_reason":"length"}]}]
        def cancel():
            if api.call_count > 1:
                raise InterruptedError()
        with self.assertRaises(InterruptedError):
            ai.review(None,[dict(kind="empty",page=1,message="Проверка")],True,cancel)
        self.assertEqual(api.call_count,2)

    def test_no_guessing_from_reasoning_or_conflicting_json(self):
        obj = '{"verdict":"issue","reason":"Разрыв"}'
        for content in [f"<think>{obj}</think>", obj+obj, "просто текст", "{}"]:
            with self.assertRaises(ValueError):
                ai.parse_answer({"choices":[{"message":{"content": content}}]})

    @staticmethod
    def tree(*paragraphs):
        c = v.c
        tree = c.ET.Element(c.w("document"))
        body = c.ET.SubElement(tree,c.w("body"))
        for text, style in paragraphs:
            p = c.ET.SubElement(body,c.w("p"))
            c.set_property(p,"pStyle",c.property_node("pStyle",style))
            if style == "Ctrl1":
                c.set_property(p,"pageBreakBefore",c.property_node("pageBreakBefore","1"))
            c.ET.SubElement(c.ET.SubElement(p,c.w("r")),c.w("t")).text = text
        return tree

    def test_short_section_only_when_complete(self):
        tree = self.tree(("Описание раздела", "Ctrl1"),("Нет данных.","CtrlAlt0"),("Следующий пункт-раздел","Ctrl1"))
        pages = [("",0),("",0),("7 Описание раздела\nНет данных.",.12),("8 Следующий пункт\x02раздел",.7)]
        self.assertEqual(v.notices(pages, tree, {}), [])
        pages[2] = ("7 Описание раздела",.09)
        self.assertEqual(v.notices(pages, tree, {})[0]["kind"], "sparse")
        pages[2] = ("",0)
        self.assertEqual(v.notices(pages, tree, {})[0]["kind"], "empty")

    def test_split_pair_and_explicit_break(self):
        labels = ["- Исследования выполнены", "Проектной организацией;", "- Второй пункт."]
        tree = self.tree(*[(s,"CtrlAlt0") for s in labels])
        pages = [(labels[0],.9),("Колонтитул\n"+" ".join(labels[1:]),.6)]
        self.assertEqual(len(list(v.split_points(tree,{},pages))),1)
        p = v.c.xp(tree,"./w:body/w:p")[1]
        v.c.set_property(p,"pageBreakBefore",v.c.property_node("pageBreakBefore","1"))
        self.assertFalse(list(v.split_points(tree,{},pages)))

    def test_short_single_list_paragraph(self):
        a,b = "- Исследования выполнены", "проектной организацией."
        tree = self.tree((a+" "+b,"CtrlAlt0"))
        self.assertEqual(len(list(v.split_points(tree,{},[(a,.99),(b,.4)]))),1)
        self.assertFalse(list(v.split_points(tree,{},[(a,.99),("другой текст",.4)])))
