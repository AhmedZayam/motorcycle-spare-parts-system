"""SRS §19.3: read-only, filtered expense PDF and real Excel (.xlsx) exports.

Exports include ALL matching rows (the on-screen ledger intentionally caps its
preview). Owner filters distinguish Collective from an individual investor; they
do not alter stock, payments, investor gross profit, or shared expense allocation.
XLSX uses Python's built-in ZIP/XML support; no Excel library required.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import os
import re
import tempfile
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZIP_DEFLATED

from .expenses import _filters, expense_owner_label
from .expense_ownership_schema import EXPENSE_SCOPE_ALL, EXPENSE_SCOPE_COLLECTIVE, ensure_expense_ownership_schema
from .report_pdf_layout import MAX_REPORT_ROWS_PER_PAGE, fit_a4_columns, iter_row_chunks


def report_snapshot(conn, *, date_from='', date_to='', category_id=None, search='',
                    investor_id=EXPENSE_SCOPE_ALL):
    """Return complete data for exactly the expense filters shown in the UI."""
    ensure_expense_ownership_schema(conn)
    clauses, args = _filters(conn, date_from, date_to, category_id, search, investor_id)
    records = conn.execute('''SELECT e.id,e.expense_date,
        COALESCE(c.category_name,'Uncategorized') category_name,
        e.description,e.amount_paisa,COALESCE(e.payment_method,'') payment_method,
        COALESCE(e.remarks,'') remarks,
        COALESCE(i.investor_code||' - '||i.full_name,'Collective') owner_label,
        e.investor_id
        FROM business_expenses e LEFT JOIN expense_categories c ON c.id=e.category_id
        LEFT JOIN investors i ON i.id=e.investor_id
        WHERE ''' + ' AND '.join(clauses) +
        ' ORDER BY e.expense_date DESC,e.created_at DESC,e.id DESC', args).fetchall()
    rows = [dict(r) for r in records]
    breakdown = defaultdict(lambda: {'count': 0, 'total_paisa': 0})
    for r in rows:
        breakdown[r['category_name']]['count'] += 1
        breakdown[r['category_name']]['total_paisa'] += int(r['amount_paisa'])
    categories = [{'category_name': name, **values} for name, values in breakdown.items()]
    categories.sort(key=lambda d: (-d['total_paisa'], d['category_name'].casefold()))
    category_name = 'All categories'
    if category_id:
        found = conn.execute('SELECT category_name FROM expense_categories WHERE id=?', (category_id,)).fetchone()
        category_name = found[0] if found else '(missing category)'
    company = conn.execute('SELECT business_name FROM company_settings WHERE id=1').fetchone() if _has_company_settings(conn) else None
    owner_label = expense_owner_label(conn, investor_id)
    owner_token = ('ALL_OWNERS' if investor_id in (None, EXPENSE_SCOPE_ALL) else
                   'COLLECTIVE' if investor_id == EXPENSE_SCOPE_COLLECTIVE else
                   re.sub(r'[^A-Za-z0-9]+', '_', owner_label).strip('_'))
    return {'rows': rows, 'count': len(rows),
            'total_paisa': sum(int(r['amount_paisa']) for r in rows),
            'categories': categories,
            'date_from': date_from or '', 'date_to': date_to or '',
            'category': category_name, 'search': search or '',
            'owner_id': investor_id, 'owner_label': owner_label, 'owner_token': owner_token,
            'company': company[0] if company and company[0] else 'Motorcycle Spare Parts',
            'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M')}


def _has_company_settings(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='company_settings'").fetchone() is not None


def _validate_path(out_path, suffix):
    target = Path(out_path).expanduser().resolve()
    if target.suffix.lower() != suffix:
        raise ValueError('Export filename must end in '+suffix)
    if not target.parent.is_dir():
        raise ValueError('Please choose an existing destination folder.')
    return target


def _report_filter_text(data):
    start = data['date_from'] or 'Beginning'
    end = data['date_to'] or 'Present'
    scope=f"Expense owner: {data.get('owner_label', 'All owners')}"
    return (f"{scope}    |    Dates: {start} to {end}"
            f"    |    Category: {data['category']}    |    Search: {data['search'] or 'None'}")


def _money(paisa):
    return f'Rs. {Decimal(int(paisa))/100:,.2f}'


def export_pdf(data, out_path):
    """Produce a minimalist, multipage landscape A4 expense report."""
    path = _validate_path(out_path, '.pdf')
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.enums import TA_RIGHT
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, LongTable, TableStyle, PageBreak
        from reportlab.pdfbase.pdfmetrics import stringWidth
    except ImportError as exc:
        raise RuntimeError('Printing PDF reports requires ReportLab. Install with: python -m pip install reportlab') from exc

    left=14*mm; right=14*mm; top=18*mm; bottom=16*mm
    black=colors.HexColor('#111111')
    gray=colors.HexColor('#666666')
    line=colors.HexColor('#D7D7D7')
    header_fill=colors.HexColor('#EEEEEE')
    styles=getSampleStyleSheet()
    title=ParagraphStyle('ExpenseReferenceTitle',parent=styles['Heading1'],fontName='Helvetica',
                         fontSize=19,leading=22,textColor=black,spaceAfter=0)
    meta=ParagraphStyle('ExpenseReferenceMeta',parent=styles['Normal'],fontName='Helvetica',
                        fontSize=8,leading=11,textColor=gray,alignment=TA_RIGHT)
    company_style=ParagraphStyle('ExpenseReferenceCompany',parent=styles['Normal'],fontName='Helvetica-Bold',
                                 fontSize=9,leading=12,textColor=black)
    info=ParagraphStyle('ExpenseReferenceInfo',parent=styles['Normal'],fontName='Helvetica',
                        fontSize=8,leading=11,textColor=gray)
    cell=ParagraphStyle('ExpenseReferenceCell',parent=styles['Normal'],fontName='Helvetica',
                        fontSize=7.8,leading=10,wordWrap='CJK',textColor=black)
    cell_right=ParagraphStyle('ExpenseReferenceCellRight',parent=cell,alignment=TA_RIGHT)
    tiny=ParagraphStyle('ExpenseReferenceTiny',parent=cell,fontSize=7.2,leading=9)
    tiny_right=ParagraphStyle('ExpenseReferenceTinyRight',parent=tiny,alignment=TA_RIGHT)
    header=ParagraphStyle('ExpenseReferenceHeader',parent=tiny,fontName='Helvetica-Bold',fontSize=8,textColor=black)
    total=ParagraphStyle('ExpenseReferenceTotal',parent=cell,fontName='Helvetica-Bold')
    total_right=ParagraphStyle('ExpenseReferenceTotalRight',parent=total,alignment=TA_RIGHT)

    def para(value, style=cell):
        clean = str(value if value is not None else '')
        return Paragraph(escape(clean).replace('\n', '<br/>'), style)

    # Size each expense column for the information it contains. Date and
    # payment method stay compact; descriptions/remarks receive room to wrap.
    expense_columns = [
        ('Date', 'expense_date', 18, 22),
        ('Category', 'category_name', 22, 34),
        ('Description', 'description', 30, 48),
        ('Amount (PKR)', 'amount_paisa', 24, 30),
        ('Method', 'payment_method', 18, 26),
        ('Remarks', 'remarks', 26, 42),
        ('Expense owner', 'owner_label', 30, 46),
    ]
    expense_specs=[]
    for label,key,minimum,maximum in expense_columns:
        samples=[label]
        for row in data['rows'][:1000]:
            value=_money(row[key]) if key=='amount_paisa' else str(row.get(key) or '')
            samples.append(value)
        measured=sorted(stringWidth(value,'Helvetica',7.2) for value in samples)
        p90=measured[min(len(measured)-1,int((len(measured)-1)*0.90))]
        desired=max(stringWidth(label,'Helvetica-Bold',8),p90)+9
        expense_specs.append((minimum*mm,maximum*mm,max(minimum*mm,min(maximum*mm,desired))))
    page,expense_widths,usable=fit_a4_columns(expense_specs,left_margin=left,right_margin=right,mm=mm)
    doc = SimpleDocTemplate(str(path), pagesize=page, leftMargin=left,
                            rightMargin=right, topMargin=top, bottomMargin=bottom,
                            title='Business Expense Report', author=data['company'])
    right_meta=(f'Generated: {escape(str(data["generated_at"]))}<br/>'
                f'Entries: {int(data["count"]):,}<br/>'
                f'Total: {_money(data["total_paisa"])}')
    masthead=Table([[para('BUSINESS EXPENSE REPORT',title),Paragraph(right_meta,meta)]],
                   colWidths=[usable*0.68,usable*0.32],hAlign='LEFT')
    masthead.setStyle(TableStyle([
        ('VALIGN',(0,0),(-1,-1),'BOTTOM'),('ALIGN',(1,0),(1,0),'RIGHT'),
        ('LINEBELOW',(0,0),(-1,-1),0.8,black),
        ('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),0),
        ('TOPPADDING',(0,0),(-1,-1),0),('BOTTOMPADDING',(0,0),(-1,-1),7),
    ]))
    story=[masthead,Spacer(1,4*mm),para(data['company'],company_style),
           para(_report_filter_text(data),info),Spacer(1,4*mm)]

    expense_header=[para('Date',header),para('Category',header),para('Description',header),
                    para('Amount (PKR)',header),para('Method',header),para('Remarks',header),
                    para('Expense owner',header)]
    expense_data_rows=[]
    for row in data['rows']:
        expense_data_rows.append([
            para(row['expense_date'],tiny),para(row['category_name'],tiny),
            para(row['description'],tiny),para(_money(row['amount_paisa']),tiny_right),
            para(row['payment_method'],tiny),para(row['remarks'],tiny),
            para(row.get('owner_label',data.get('owner_label','Collective')),tiny),
        ])
    if not expense_data_rows:
        expense_data_rows=[[para('No expenses match these filters.',cell)]+['']*6]
    expense_total_row=[para('TOTAL',total),'','',para(_money(data['total_paisa']),total_right),'','','']
    expense_chunks=list(iter_row_chunks(expense_data_rows,MAX_REPORT_ROWS_PER_PAGE))
    for chunk_index,chunk in enumerate(expense_chunks):
        if chunk_index:
            story.append(PageBreak())
        table_rows=[expense_header]+chunk
        is_final=chunk_index==len(expense_chunks)-1
        if is_final:
            table_rows.append(expense_total_row)
        table=LongTable(table_rows,colWidths=expense_widths,repeatRows=1,
                        hAlign='LEFT',splitByRow=1)
        table_style=[
            ('BACKGROUND',(0,0),(-1,0),header_fill),
            ('LINEABOVE',(0,0),(-1,0),0.8,black),('LINEBELOW',(0,0),(-1,0),0.8,black),
            ('LINEBELOW',(0,1),(-1,-2 if is_final else -1),0.25,line),
            ('VALIGN',(0,0),(-1,-1),'TOP'),
            ('TOPPADDING',(0,0),(-1,0),6),('BOTTOMPADDING',(0,0),(-1,0),6),
            ('TOPPADDING',(0,1),(-1,-1),4),('BOTTOMPADDING',(0,1),(-1,-1),4),
            ('LEFTPADDING',(0,0),(-1,-1),4),('RIGHTPADDING',(0,0),(-1,-1),4),
        ]
        if is_final:
            table_style.extend([
                ('BACKGROUND',(0,-1),(-1,-1),colors.HexColor('#F2F2F2')),
                ('LINEABOVE',(0,-1),(-1,-1),0.8,black),
                ('SPAN',(0,-1),(2,-1)),('SPAN',(3,-1),(6,-1)),
            ])
        if not data['rows']:
            table_style.append(('SPAN',(0,1),(-1,1)))
        table.setStyle(TableStyle(table_style))
        story.append(table)

    if data['categories']:
        # Keep the category summary on its own pages so its rows never inflate
        # the 20-row allowance used by the expense ledger pages.
        story.append(PageBreak())
        category_header=[para('Category',header),para('Entries',header),para('Amount (PKR)',header)]
        category_rows=[[para(category['category_name'],tiny),
                         para(str(category['count']),tiny_right),
                         para(_money(category['total_paisa']),tiny_right)]
                        for category in data['categories']]
        # The category summary is also a full-width table; its descriptive
        # category column receives the remaining space after compact totals.
        category_width=usable-50*mm
        for chunk_index,chunk in enumerate(iter_row_chunks(category_rows,MAX_REPORT_ROWS_PER_PAGE)):
            if chunk_index:
                story.append(PageBreak())
            story.extend([para('CATEGORY BREAKDOWN',company_style),Spacer(1,2*mm)])
            category_table=LongTable([category_header]+chunk,
                                     colWidths=[category_width,18*mm,32*mm],
                                     repeatRows=1,hAlign='LEFT',splitByRow=1)
            category_table.setStyle(TableStyle([
                ('BACKGROUND',(0,0),(-1,0),header_fill),
                ('LINEABOVE',(0,0),(-1,0),0.7,black),('LINEBELOW',(0,0),(-1,0),0.7,black),
                ('LINEBELOW',(0,1),(-1,-1),0.25,line),
                ('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#FAFAFA')]),
                ('VALIGN',(0,0),(-1,-1),'TOP'),
                ('BOTTOMPADDING',(0,0),(-1,-1),4),('TOPPADDING',(0,0),(-1,-1),4),
                ('LEFTPADDING',(0,0),(-1,-1),4),('RIGHTPADDING',(0,0),(-1,-1),4),
            ]))
            story.append(category_table)

    def footer(canvas, document):
        canvas.saveState()
        canvas.setStrokeColor(line)
        canvas.setLineWidth(0.35)
        canvas.line(left,9*mm,page[0]-right,9*mm)
        canvas.setFont('Helvetica',7.5)
        canvas.setFillColor(gray)
        canvas.drawString(left,5*mm,'Read-only expense report  |  No investor allocations')
        canvas.drawRightString(page[0]-right,5*mm,f'Page {document.page}')
        canvas.restoreState()

    def later_page(canvas, document):
        footer(canvas,document)
        canvas.saveState()
        canvas.setFont('Helvetica-Bold',8)
        canvas.setFillColor(gray)
        canvas.drawString(left,page[1]-10*mm,'BUSINESS EXPENSE REPORT')
        canvas.setStrokeColor(line)
        canvas.setLineWidth(0.35)
        canvas.line(left,page[1]-12*mm,page[0]-right,page[1]-12*mm)
        canvas.restoreState()

    doc.build(story,onFirstPage=footer,onLaterPages=later_page)
    return path


# Write SpreadsheetML directly (no third-party library in the customer's app).
_XML_BAD = re.compile(r'[\x00-\x08\x0B\x0C\x0E-\x1F\uFFFE\uFFFF]')

def _xml(value):
    return escape(_XML_BAD.sub('', str(value if value is not None else '')), {'"':'&quot;',"'":'&apos;'})


def _column(n):
    letters = ''
    while n:
        n, rem = divmod(n-1,26)
        letters = chr(65+rem)+letters
    return letters


def _str_cell(row, col, text, style=0):
    pos=f'{_column(col)}{row}'
    return f'<c r="{pos}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{_xml(text)}</t></is></c>'


def _num_cell(row, col, number, style=0):
    pos=f'{_column(col)}{row}'
    return f'<c r="{pos}" s="{style}"><v>{number}</v></c>'


def _sheet(rows, *, widths, freeze_row, filter_range=None, merge=None):
    block = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
             '<sheetViews><sheetView workbookViewId="0" showGridLines="0">',
             f'<pane ySplit="{freeze_row}" topLeftCell="A{freeze_row+1}" activePane="bottomLeft" state="frozen"/>',
             '</sheetView></sheetViews>',
             '<cols>'+''.join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i,w in enumerate(widths,1))+'</cols>',
             '<sheetData>']
    for i,cells in enumerate(rows,1):
        block.append(f'<row r="{i}">'+''.join(cells)+'</row>')
    block.append('</sheetData>')
    # OOXML worksheet element order is defined by ECMA-376 CT_Worksheet.
    # Excel requires autoFilter BEFORE mergeCells.  The previous exporter wrote
    # mergeCells first, which is well-formed XML but makes Excel repair Sheet1.
    if filter_range:
        block.append(f'<autoFilter ref="{_xml(filter_range)}"/>')
    if merge:
        block.append('<mergeCells count="'+str(len(merge))+'">'+''.join(f'<mergeCell ref="{_xml(a)}"/>' for a in merge)+'</mergeCells>')
    block.append('</worksheet>')
    return ''.join(block)


def _styles(*, align_left=False):
    """Shared restrained black/grey workbook theme for all report exports."""
    alignment = (' applyAlignment="1"><alignment horizontal="left" vertical="top"/></xf>'
                 if align_left else '/>')
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<numFmts count="1"><numFmt numFmtId="164" formatCode="&quot;Rs. &quot;#,##0.00"/></numFmts>
<fonts count="4">
<font><sz val="10"/><color rgb="FF222222"/><name val="Calibri"/></font>
<font><b/><sz val="18"/><color rgb="FF111111"/><name val="Calibri"/></font>
<font><b/><sz val="10"/><color rgb="FF111111"/><name val="Calibri"/></font>
<font><sz val="9"/><color rgb="FF666666"/><name val="Calibri"/></font>
</fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill>
<fill><patternFill patternType="gray125"/></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFECECEC"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="3">
<border><left/><right/><top/><bottom/><diagonal/></border>
<border><left/><right/><top/><bottom style="thin"><color rgb="FF999999"/></bottom><diagonal/></border>
<border><left/><right/><top style="thin"><color rgb="FF555555"/></top><bottom/><diagonal/></border>
</borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="7">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"{alignment}
<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"{alignment}
<xf numFmtId="0" fontId="2" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"{alignment}
<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"{alignment}
<xf numFmtId="164" fontId="2" fillId="0" borderId="2" xfId="0" applyFont="1" applyNumberFormat="1" applyBorder="1"{alignment}
<xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0" applyFont="1"{alignment}
<xf numFmtId="0" fontId="2" fillId="0" borderId="2" xfId="0" applyFont="1" applyBorder="1"{alignment}
</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>''' 


def _make_xlsx(data, path):
    main = [
        [_str_cell(1,1,data['company'],5)],
        [_str_cell(2,1,'BUSINESS EXPENSE REPORT',1)],
        [_str_cell(3,1,'Generated: '+data['generated_at'],5)],
        [_str_cell(4,1,_report_filter_text(data),5)],
        [_str_cell(5,1,'Filtered entries: '+str(data['count'])),_str_cell(5,4,'Total (PKR)'),_num_cell(5,5,Decimal(data['total_paisa'])/100,4)],
        [],[],
        [_str_cell(8,c,t,2) for c,t in enumerate(('Date','Category','Description','Amount (PKR)','Payment method','Remarks','Transaction ID','Expense owner'),1)],
    ]
    for i,r in enumerate(data['rows'], start=9):
        main.append([_str_cell(i,1,r['expense_date']),_str_cell(i,2,r['category_name']),
                     _str_cell(i,3,r['description']),_num_cell(i,4,Decimal(int(r['amount_paisa']))/100,3),
                     _str_cell(i,5,r['payment_method']),_str_cell(i,6,r['remarks']),_str_cell(i,7,r['id']),
                     _str_cell(i,8,r.get('owner_label',data.get('owner_label','Collective')))])
    foot = len(main)+1
    main.append([_str_cell(foot,1,'GRAND TOTAL',6),_num_cell(foot,4,Decimal(data['total_paisa'])/100,4)])
    summaries = [[_str_cell(1,1,'CATEGORY TOTALS',1)],
                 [_str_cell(2,1,_report_filter_text(data),5)],
                 [_str_cell(3,1,'Total entries: '+str(data['count']),5)], [],
                 [_str_cell(5,1,'Category',2),_str_cell(5,2,'Entries',2),_str_cell(5,3,'Amount (PKR)',2)]]
    for i,r in enumerate(data['categories'],start=6):
        summaries.append([_str_cell(i,1,r['category_name']),_num_cell(i,2,r['count']),
                          _num_cell(i,3,Decimal(r['total_paisa'])/100,3)])
    summaries.append([_str_cell(len(summaries)+1,1,'GRAND TOTAL',6),
                      _num_cell(len(summaries)+1,2,data['count']),
                      _num_cell(len(summaries)+1,3,Decimal(data['total_paisa'])/100,4)])
    s1 = _sheet(main,widths=[15,24,53,21,20,53,39,36],freeze_row=8,
                filter_range=f'A8:H{max(9,foot-1)}',merge=['A1:H1','A2:H2','A3:H3','A4:H4'])
    s2 = _sheet(summaries,widths=[34,17,24],freeze_row=5,filter_range=None,merge=['A1:C1','A2:C2'])
    with ZipFile(path,'w',ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml','''<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>''')
        z.writestr('_rels/.rels','''<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>''')
        z.writestr('xl/workbook.xml','''<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="Expenses" sheetId="1" r:id="rId1"/><sheet name="Category Totals" sheetId="2" r:id="rId2"/></sheets>
</workbook>''')
        z.writestr('xl/_rels/workbook.xml.rels','''<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>''')
        z.writestr('xl/styles.xml',_styles())
        z.writestr('xl/worksheets/sheet1.xml',s1)
        z.writestr('xl/worksheets/sheet2.xml',s2)


def export_xlsx(data,out_path):
    """Produce a styled, filterable Excel workbook without any external library."""
    target = _validate_path(out_path,'.xlsx')
    fd,tmp=tempfile.mkstemp(prefix='.expenses_export_',suffix='.xlsx',dir=target.parent)
    os.close(fd)
    try:
        _make_xlsx(data, tmp)
        with ZipFile(tmp,'r') as z:
            if z.testzip() is not None:
                raise RuntimeError('Excel workbook ZIP verification failed.')
        os.replace(tmp,target)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    return target
