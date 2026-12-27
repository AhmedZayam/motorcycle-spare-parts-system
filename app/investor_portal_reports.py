"""Phase 4.3: investor-scoped, read-only report exports from last synced snapshot.

Never query the raw shop.db: the server supplies investor_view(), already scoped by
session. Every export has a maximum of the records available in that snapshot.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from html import escape as html_escape
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED
import re

from .investor_auth_server import AccountError
from .expense_reports import _sheet, _str_cell, _num_cell, _styles
from .report_export_preferences import portal_report_filename

ALLOWED = ('inventory', 'sales', 'receivables', 'monthly', 'factory')
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')

from .report_pdf_layout import MAX_REPORT_ROWS_PER_PAGE, fit_a4_columns, iter_row_chunks

def _date(value):
    if not value:
        return ''
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise AccountError('Use dates in YYYY-MM-DD format.')
    try:
        parsed = date.fromisoformat(value)
    except ValueError as e:
        raise AccountError('Choose a valid calendar date.') from e
    if not 2000 <= parsed.year <= 2100:
        raise AccountError('Choose a date between 2000 and 2100.')
    return value


def _money(value):
    return Decimal(int(value or 0)) / 100


def _item(row, name, default=''):
    v = row.get(name, default)
    return default if v is None else v


def report_data(view, report, date_from='', date_to=''):
    """Model shared by PDF, XLSX, and the portal; no cross-investor joins."""
    if report not in ALLOWED:
        raise AccountError('Unknown report type.', 404)
    start, end = _date(date_from), _date(date_to)
    if start and end and start > end:
        raise AccountError('From date cannot be after To date.')
    investor = view['investor']
    factory = view.get('collective_factory') or {}

    def filtered(rows, key, month=False):
        output = []
        for r in rows:
            value = str(_item(r, key))
            if (start and value < start[:7 if month else 10]) or (end and value > end[:7 if month else 10]):
                continue
            output.append(r)
        return output

    cols = []
    rows = []
    limit_info = ''
    if report == 'inventory':
        cols = [('SKU',False),('Product',False),('Unit',False),('Available',False),('Defective',False),('Stock value (PKR)',True)]
        for p in investor.get('inventory',[]):
            rows.append((_item(p,'sku'), _item(p,'product_name'), _item(p,'unit'),
                         _item(p,'available_qty','0'), _item(p,'defective_qty','0'),
                         _money(_item(p,'stock_value_paisa',0))))
    elif report == 'sales':
        cols = [('Sale date',False),('Invoice',False),('Customer',False),('SKU',False),('Product',False),('Quantity',False),('Investor revenue (PKR)',True)]
        for p in filtered(investor.get('recent_sales',[]),'actual_sale_date'):
            rows.append((_item(p,'actual_sale_date'), _item(p,'invoice_number'), _item(p,'customer'),
                         _item(p,'sku'), _item(p,'product'),_item(p,'quantity','0'),
                         _money(_item(p,'net_sales_revenue_paisa',0))))
        limit_info = 'Recent transactions only (up to 50 synced sale allocations).'
    elif report == 'receivables':
        cols = [('Sale date',False),('Invoice',False),('Customer',False),('Investor receivable (PKR)',True),
                ('Paid (PKR)',True),('Outstanding (PKR)',True)]
        for p in filtered(investor.get('recent_invoice_receivables',[]),'actual_sale_date'):
            rows.append((_item(p,'actual_sale_date'), _item(p,'invoice_number'), _item(p,'customer'),
                         _money(_item(p,'net_receivable_paisa',0)), _money(_item(p,'amount_paid_paisa',0)),
                         _money(_item(p,'outstanding_amount_paisa',0))))
        limit_info = 'Recent invoices only (up to 100 synced invoices); balances are current snapshot amounts, not historical as-of-date balances.'
    elif report == 'monthly':
        cols = [('Month',False),('Invoices',False),('Sales before credit notes (PKR)',True)]
        for p in filtered(investor.get('monthly_sales_before_credits',[]),'month',month=True):
            rows.append((_item(p,'month'), str(_item(p,'invoice_count',0)),
                         _money(_item(p,'allocated_sales_before_credits_paisa',0))))
        limit_info = 'Recent 24 months only; revenue shown before later credit notes.'
    elif report == 'factory':
        cols = [('Collective factory measure',False),('PKR',True)]
        keys = [('gross_purchase_value_paisa','Gross factory purchases'),
                ('purchase_returns_paisa','Factory returns'),
                ('net_purchase_value_paisa','Net factory purchases'),
                ('total_factory_payments_paisa','Factory payments'),
                ('remaining_to_pay_paisa','Factory balance due'),
                ('factory_credit_paisa','Factory credit')]
        for key,label in keys:
            if key in factory:
                rows.append((label,_money(factory[key])))
    label = {'inventory':'Current Inventory','sales':'Recent Sales','receivables':'Customer Outstanding',
             'monthly':'Monthly Sales','factory':'Collective Factory Summary'}[report]
    return {'title':label,'columns':cols,'rows':rows,'last_synced_at':view.get('last_synced_at','Never'),
            'investor_name':str(_item(investor,'investor_name','Investor')),
            'investor_code':str(_item(investor,'investor_code','')),
            'date_from':start,'date_to':end,'limit_note':limit_info,
            'report':report,'current_snapshot':report in ('inventory','factory','receivables')}



def export_filename(report, fmt):
    """Safe browser-download filename identifying investor or collective scope."""
    try:
        return portal_report_filename(report,fmt)
    except ValueError as exc:
        raise AccountError(str(exc))


def _as_text(value):
    if isinstance(value, Decimal):
        return f'Rs. {value:,.2f}'
    return str(value if value is not None else '')


def make_xlsx(report):
    count=len(report['columns'])
    upto='A' if count==1 else chr(64+count)
    rows = [
        [_str_cell(1,1,'MOTORCYCLE SPARE PARTS',5)],
        [_str_cell(2,1,report['title'],1)],
        [_str_cell(3,1,'Investor: '+report['investor_name']+' ('+report['investor_code']+')',5)],
        [_str_cell(4,1,'Last synchronized: '+report['last_synced_at'],5)],
        [_str_cell(5,1,'Date filter: '+(report['date_from'] or 'Beginning')+' to '+(report['date_to'] or 'Present'),5)],
        [_str_cell(6,1,report['limit_note'] or 'Current synchronized snapshot',5)],
        [_str_cell(7,1,'Matching records: '+str(len(report['rows'])),5)],
        [_str_cell(8,j,title,2) for j,(title,_) in enumerate(report['columns'],1)],
    ]
    for ri,row in enumerate(report['rows'],9):
        cells=[]
        for j,(value,(_,is_money)) in enumerate(zip(row,report['columns']),1):
            cells.append(_num_cell(ri,j,value,3) if is_money else _str_cell(ri,j,_as_text(value)))
        rows.append(cells)
    widths=[]
    for title,is_money in report['columns']:
        widths.append(22 if is_money else max(15,min(38,len(title)*1.45+6)))
    sheet=_sheet(rows,widths=widths,freeze_row=8,
                 filter_range=f'A8:{upto}{max(8,8+len(report["rows"]))}',
                 merge=[f'A{i}:{upto}{i}' for i in range(1,8)] if count>1 else None)
    with BytesIO() as buf:
        with ZipFile(buf,'w',ZIP_DEFLATED) as z:
            z.writestr('[Content_Types].xml','''<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>''')
            z.writestr('_rels/.rels','''<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>''')
            z.writestr('xl/workbook.xml','''<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Investor Report" sheetId="1" r:id="rId1"/></sheets></workbook>''')
            z.writestr('xl/_rels/workbook.xml.rels','''<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>''')
            z.writestr('xl/styles.xml',_styles())
            z.writestr('xl/worksheets/sheet1.xml',sheet)
        return buf.getvalue()


def make_pdf(report):
    # Create a report-specific investor PDF with repeated headers and page numbers.
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.enums import TA_RIGHT
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer,Table,LongTable,TableStyle,PageBreak
        from reportlab.pdfbase.pdfmetrics import stringWidth
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    except ImportError as exc:
        raise RuntimeError('PDF reports require ReportLab.') from exc

    b=BytesIO()
    left=15*mm; right=15*mm; top=18*mm; bottom=16*mm

    # Use each investor report's actual header/value lengths. Short fields such
    # as dates, invoice numbers and quantities stay narrow; customer/product
    # names wrap within a controlled width; money columns remain compact.
    widths=[]
    width_specs=[]
    for index,(label,is_money) in enumerate(report['columns']):
        low_label=label.lower()
        values=[str(row[index] if index<len(row) else '') for row in report['rows'][:1000]]
        if is_money:
            minimum,maximum=24,30
        elif 'date' in low_label or low_label=='month':
            minimum,maximum=18,23
        elif 'invoice' in low_label or low_label=='sku':
            minimum,maximum=18,28
        elif 'quantity' in low_label or low_label in ('available','defective','invoices'):
            minimum,maximum=15,21
        elif any(word in low_label for word in ('customer','product','measure')):
            minimum,maximum=27,43
        elif low_label=='unit':
            minimum,maximum=12,17
        else:
            minimum,maximum=19,32
        measured=sorted(stringWidth(value,'Helvetica',7.2) for value in [label]+values)
        p90=measured[min(len(measured)-1,int((len(measured)-1)*0.90))]
        desired=max(stringWidth(label,'Helvetica-Bold',8),p90)+9
        width_specs.append((minimum*mm,maximum*mm,max(minimum*mm,min(maximum*mm,desired))))
    page,widths,usable=fit_a4_columns(width_specs,left_margin=left,right_margin=right,mm=mm)

    black=colors.HexColor('#111111')
    gray=colors.HexColor('#666666')
    line=colors.HexColor('#D7D7D7')
    header_fill=colors.HexColor('#EEEEEE')
    s=getSampleStyleSheet()
    title_style=ParagraphStyle('InvestorReferenceTitle',parent=s['Heading1'],fontName='Helvetica',
                               fontSize=19,leading=22,textColor=black,spaceAfter=0)
    meta_style=ParagraphStyle('InvestorReferenceMeta',parent=s['Normal'],fontSize=8,leading=11,
                              textColor=gray,alignment=TA_RIGHT)
    brand_style=ParagraphStyle('InvestorReferenceBrand',parent=s['Normal'],fontName='Helvetica-Bold',
                               fontSize=8.5,leading=11,textColor=black)
    info_style=ParagraphStyle('InvestorReferenceInfo',parent=s['Normal'],fontSize=8,leading=11,textColor=gray)
    cell=ParagraphStyle('InvestorReferenceCell',parent=s['Normal'],fontName='Helvetica',
                        fontSize=7.8,leading=10,wordWrap='CJK',textColor=black)
    cell_right=ParagraphStyle('InvestorReferenceCellRight',parent=cell,alignment=TA_RIGHT)
    header=ParagraphStyle('InvestorReferenceHeader',parent=cell,fontName='Helvetica-Bold',
                          fontSize=8,textColor=black)
    header_right=ParagraphStyle('InvestorReferenceHeaderRight',parent=header,alignment=TA_RIGHT)

    def p(text,style=cell):
        return Paragraph(html_escape(_as_text(text)).replace('\n','<br/>'),style)

    doc=SimpleDocTemplate(b,pagesize=page,leftMargin=left,rightMargin=right,
                          topMargin=top,bottomMargin=bottom,title=report['title'],
                          author='Motorcycle Spare Parts')
    right_meta=(f'Investor: {html_escape(report["investor_name"])} ({html_escape(report["investor_code"])})<br/>'
                f'Last synchronized: {html_escape(report["last_synced_at"])}<br/>'
                f'Records: {len(report["rows"]):,}')
    masthead=Table([[p(report['title'],title_style),Paragraph(right_meta,meta_style)]],
                   colWidths=[usable*0.66,usable*0.34],hAlign='LEFT')
    masthead.setStyle(TableStyle([
        ('VALIGN',(0,0),(-1,-1),'BOTTOM'),('ALIGN',(1,0),(1,0),'RIGHT'),
        ('LINEBELOW',(0,0),(-1,-1),0.8,black),
        ('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),0),
        ('TOPPADDING',(0,0),(-1,-1),0),('BOTTOMPADDING',(0,0),(-1,-1),7),
    ]))
    story=[masthead,Spacer(1,4*mm),p('MOTORCYCLE SPARE PARTS',brand_style),
           p('Date filter: '+(report['date_from'] or 'Beginning')+' to '+(report['date_to'] or 'Present'),info_style),
           p(report['limit_note'] or 'Current synchronized snapshot',info_style),Spacer(1,4*mm)]

    table_header=[p(col[0],header_right if col[1] else header) for col in report['columns']]
    investor_rows=[]
    for row in report['rows']:
        investor_rows.append([p(value,cell_right if report['columns'][i][1] else cell)
                              for i,value in enumerate(row)])
    if not investor_rows:
        investor_rows=[[p('No records match these filters.')]+['']*(len(report['columns'])-1)]

    for chunk_index,chunk in enumerate(iter_row_chunks(investor_rows,MAX_REPORT_ROWS_PER_PAGE)):
        if chunk_index:
            story.append(PageBreak())
        t=LongTable([table_header]+chunk,colWidths=widths,repeatRows=1,
                    hAlign='LEFT',splitByRow=1)
        table_style=[
            ('BACKGROUND',(0,0),(-1,0),header_fill),
            ('LINEABOVE',(0,0),(-1,0),0.8,black),('LINEBELOW',(0,0),(-1,0),0.8,black),
            ('LINEBELOW',(0,1),(-1,-1),0.25,line),
            ('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#FAFAFA')]),
            ('VALIGN',(0,0),(-1,-1),'TOP'),
            ('TOPPADDING',(0,0),(-1,0),6),('BOTTOMPADDING',(0,0),(-1,0),6),
            ('TOPPADDING',(0,1),(-1,-1),4),('BOTTOMPADDING',(0,1),(-1,-1),4),
            ('LEFTPADDING',(0,0),(-1,-1),4),('RIGHTPADDING',(0,0),(-1,-1),4),
        ]
        if not report['rows']:
            table_style.append(('SPAN',(0,1),(-1,1)))
        t.setStyle(TableStyle(table_style))
        story.append(t)

    def footer(canvas,document):
        canvas.saveState()
        canvas.setStrokeColor(line)
        canvas.setLineWidth(0.35)
        canvas.line(left,9*mm,page[0]-right,9*mm)
        canvas.setFont('Helvetica',7.5)
        canvas.setFillColor(gray)
        canvas.drawString(left,5*mm,'Investor-scoped synchronized snapshot')
        canvas.drawRightString(page[0]-right,5*mm,f'Page {document.page}')
        canvas.restoreState()

    def later_page(canvas,document):
        footer(canvas,document)
        canvas.saveState()
        canvas.setFont('Helvetica-Bold',8)
        canvas.setFillColor(gray)
        canvas.drawString(left,page[1]-10*mm,report['title'])
        canvas.setStrokeColor(line)
        canvas.setLineWidth(0.35)
        canvas.line(left,page[1]-12*mm,page[0]-right,page[1]-12*mm)
        canvas.restoreState()

    doc.build(story,onFirstPage=footer,onLaterPages=later_page)
    return b.getvalue()

