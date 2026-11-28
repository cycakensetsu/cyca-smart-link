"""Synthetic controls. No assertion that these are unobserved AI response fields."""
import copy
import hashlib
import unittest
import fitz
from native_cover_evidence import prove, summary_conditions
from extraction_batch import reconcile_document_results
from amount_only_lines import attach, verified, pricing_rows, restore_original_fields, PROOF_KEY
from test_cover_double_counting import fixture, original_pdf, NAME


class PhysicalOriginalTotals(unittest.TestCase):
    def test_individual_ocr_conditions_no_inferred_values(self):
        base=dict(__page_number='１',改小計='￥545,000円',消費税='54,500',工事費計='599,500')
        self.assertTrue(summary_conditions(base,2)['coherent'])
        for field,key,value,state in [
            ('page','__page_number',None,'missing'),('page','__page_number',0,'invalid'),
            ('page','__page_number',3,'invalid'),('net','改小計',None,'missing'),
            ('net','改小計','不明','invalid'),('tax','消費税',None,'missing'),
            ('tax','消費税',float('nan'),'invalid'),('gross','工事費計',None,'missing')]:
            with self.subTest(field=field,value=value):
                result=summary_conditions(dict(base,**{key:value}),2)
                self.assertEqual(result[field]['state'],state)
                self.assertIsNone(result[field]['value'] if field!='page' else None)
        self.assertEqual(summary_conditions(dict(base,税抜合計=1),2)['net']['state'],'conflict')
        self.assertFalse(summary_conditions(dict(base,工事費計=545000),2)['coherent'])

    def test_bad_ocr_totals_are_archived_and_only_printed_totals_are_active(self):
        rows,ss=fixture(); ss[0].update(__page_number=None,改小計=None,消費税=None,工事費計=545000)
        source=dict(name=NAME,pages=2)
        out,summaries=reconcile_document_results([source],rows,ss,original_reader=lambda _:original_pdf())
        self.assertEqual((len(out),sum(r['金額'] for r in out)),(15,545000))
        canonical=next(s for s in summaries if s.get('原本合計根拠'))
        self.assertEqual([canonical[k] for k in ('改小計','消費税','工事費計')],[545000,54500,599500])
        archived=next(s['__ocr_summary_original'] for s in summaries if s.get('__ocr_summary_original'))
        self.assertIsNone(archived['改小計']);self.assertEqual(archived['工事費計'],545000)
        reasons={d['reason'] for d in source['aggregate_check_diagnostics']}
        self.assertTrue({'ocr_page_missing','ocr_net_missing','ocr_tax_missing'}<=reasons)

    def test_missing_amount_page_or_field_boundary_never_removes(self):
        for field,value in [('金額',None),('__page_number',None),('__page_number',3),
                            ('数量',2),('単位','組'),('単価',1),('品名','同額の別工事')]:
            rows,ss=fixture();rows[-1][field]=value
            with self.subTest(field=field,value=value):
                result=prove(original_pdf(),NAME,rows,ss,explain=True)
                self.assertFalse(result['proofs'])
                out,_=reconcile_document_results([dict(name=NAME,pages=2)],rows,ss,original_reader=lambda _:original_pdf())
                self.assertTrue(any(r['品名']=='補修作業 A' for r in out))

    def test_unread_offset_rows_and_missing_expense_never_approved(self):
        rows,ss=fixture();data=original_pdf()
        doc=fitz.open(stream=data,filetype='pdf')
        doc[0].insert_text((300,65),'追加費用 100',fontname='japan',fontsize=10)
        doc[0].insert_text((300,90),'控除 -100',fontname='japan',fontsize=10)
        self.assertFalse(prove(doc.tobytes(),NAME,rows,ss))
        self.assertFalse(prove(data,NAME,[r for r in rows if r['品名']!='諸経費'],ss))

    def test_text_backed_cover_recovers_only_proved_amounts_after_ocr_omission(self):
        rows, summaries = fixture()
        data = original_pdf()
        only_detail = [row for row in rows if row['__page_number'] == 2]
        source = dict(name=NAME, pages=2, id=hashlib.sha256(data).hexdigest())
        for attempt in (only_detail, only_detail + [rows[2]], only_detail + [rows[0], rows[1]]):
            with self.subTest(row_count=len(attempt)):
                records, result = reconcile_document_results([source], attempt, summaries,
                                                             original_reader=lambda _:data)
                self.assertEqual((len(records), sum(row['金額'] for row in records)), (15, 545000))
                recovered = {row['品名']: row for row in records if row.get('__native_amount_line')}
                for name, amount in (('法定福利費', 20000), ('端数調整', -5000)):
                    self.assertEqual(recovered[name]['金額'], amount)
                    self.assertIsNone(recovered[name].get('数量'))
                    self.assertTrue(recovered[name]['__summary_only'])
                self.assertEqual(len([s for s in result if s.get('原本合計根拠')]), 1)

        for attempt, pdf in ((only_detail[:-1], data),
                             (only_detail + [dict(rows[2], 金額=30001)], data),
                             (only_detail, original_pdf(tail_fee=True))):
            records, _ = reconcile_document_results([source], attempt, summaries, original_reader=lambda _:pdf)
            self.assertFalse(any(row.get('__native_amount_line') for row in records))

    def test_scan_mixed_or_missing_explicit_original_total_stops(self):
        rows,ss=fixture();data=original_pdf()
        for page_no in (0,1):
            original=fitz.open(stream=data,filetype='pdf'); pix=original[page_no].get_pixmap()
            replacement=fitz.open(); p=replacement.new_page(width=original[page_no].rect.width,height=original[page_no].rect.height)
            p.insert_image(p.rect,pixmap=pix)
            original.delete_page(page_no);original.insert_pdf(replacement,start_at=page_no)
            self.assertFalse(prove(original.tobytes(),NAME,rows,ss))
        original=fitz.open(stream=data,filetype='pdf')
        for rect in original[0].search_for('税抜合計'):
            original[0].add_redact_annot(rect,fill=(1,1,1))
        original[0].apply_redactions()
        self.assertFalse(prove(original.tobytes(),NAME,rows,ss))

    def test_cached_fifteen_does_not_add_aggregate_or_lose_original_proof(self):
        rows,ss=fixture()
        for r in rows[:4]:r.update(数量=None,単位=None,単価=None)
        data=original_pdf();source=dict(name=NAME,pages=2,id=hashlib.sha256(data).hexdigest())
        for _ in range(3):
            rows,ss=reconcile_document_results([source],rows,ss,original_reader=lambda _:data)
            self.assertEqual((len(rows),sum(r['金額'] for r in rows)),(15,545000))
            self.assertEqual(len(source['native_amount_line_proofs']),3)
            self.assertEqual(len([s for s in ss if s.get('原本合計根拠')]),1)
            self.assertTrue(all(rows[i]['数量'] is None for i in (0,1)))
            self.assertEqual(rows[2]['金額'],-5000)
            self.assertEqual(len([r for r in rows if r['金額']==20000]),4)

    def test_cover_adjustment_ai_accounting_fields_use_proved_printed_amount_only(self):
        rows, summaries = fixture()
        original = original_pdf()
        rows[4]['工事種別'] = '未分類'
        source = dict(name=NAME, pages=2, id=hashlib.sha256(original).hexdigest())
        output, _ = reconcile_document_results([source], rows, summaries, original_reader=lambda _:original)
        adjustment = next(row for row in output if row['品名'] == '端数調整')
        self.assertEqual((adjustment['数量'], adjustment['単位'], adjustment['単価']), (None, None, None))
        self.assertEqual((adjustment['金額'], adjustment['工事種別']), (-5000, '諸経費'))
        self.assertTrue(adjustment['__summary_only'])
        self.assertEqual(adjustment['__native_amount_line']['evidence'], '端数調整-5,000')

    def test_amount_only_requires_registered_original_bound_unchanged_fee(self):
        data=original_pdf(); sid=hashlib.sha256(data).hexdigest()
        proof=dict(kind='printed_amount_only_fee',source_sha256=sid,page=1,name='諸経費',amount=30000,evidence='諸経費30,000')
        source=dict(id=sid,native_amount_line_proofs=[proof])
        row=dict(原本ID=sid,ページ=1,品名='諸経費',数量='',単位='',原価単価='',原価金額=30000,見積単価='',備考='数量要確認 / 単位要確認 / 単価要確認')
        attach(row,source); self.assertTrue(verified(row,source));original=copy.deepcopy(row)
        priced=pricing_rows([row],{sid:source})
        self.assertEqual((priced[0]['数量'],priced[0]['原価単価']),(1,30000))
        self.assertEqual(row,original)
        from pricing_options import input_context, choice_for, build_options
        from estimate_review import Target
        from pricing_options_ui import reconcile_inputs
        targets=[Target('全体','全体','上乗せ額',1000)]
        self.assertEqual(input_context([row],targets,.1,0),input_context(priced,targets,.1,0))
        options=build_options(priced,targets)
        state={'review_pricing_choice':choice_for(options,False)}
        self.assertFalse(reconcile_inputs(state,[row],targets,.1,0))
        self.assertTrue(reconcile_inputs(state,[dict(row,原価金額=30001)],targets,.1,0))
        restore_original_fields(priced);self.assertEqual([priced[0][k] for k in ('数量','単位','原価単価')],['','',''])
        for key,value in [('原価金額',30001),('ページ',2),('品名','本物工事'),('数量',1),('原本ID','other')]:
            changed=dict(row,**{key:value})
            self.assertFalse(verified(changed,source) if key!='原本ID' else pricing_rows([changed],{sid:source})[0].get('__amount_only_calculation',False))
        self.assertFalse(verified(row,dict(id=sid)))
        changed=copy.deepcopy(row);changed[PROOF_KEY]['evidence']='偽の根拠'
        self.assertFalse(verified(changed,source))

    def test_unseparated_or_metadata_disguised_tail_is_not_ignored(self):
        rows,ss=fixture()
        for line in ('追加工事30000','工事名:追加工事 1 組 30000 30000',
                     '工事名:追加工事 30000','追加工事30,000円(別途)'):
            for y in (25,450):
                doc=fitz.open(stream=original_pdf(),filetype='pdf')
                doc[-1].insert_text((30,y),line,fontname='japan',fontsize=10)
                self.assertFalse(prove(doc.tobytes(),NAME,rows,ss))

    def test_amount_only_welfare_keeps_material_basis_warning(self):
        from round_pricing import price_findings, adjustable
        row=dict(行ID='fee',品名='法定福利費',数量=1,単位='式',原価単価=20001,原価金額=20001,__amount_only_calculation=True)
        self.assertFalse(adjustable(row))
        findings=price_findings([row],[dict(row,見積金額=25001,見積単価=25001)])
        self.assertEqual(findings[0]['kind'],'welfare_basis')

    def test_ocr_supplied_privilege_is_removed(self):
        rows,ss=fixture();rows[2]['__native_amount_line']=dict(kind='printed_amount_only_fee')
        out,_=reconcile_document_results([dict(name=NAME,pages=2)],rows,ss,original_reader=lambda _:b'not pdf')
        self.assertFalse(any(r.get('__native_amount_line') for r in out))
