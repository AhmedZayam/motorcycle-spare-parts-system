"""Print-ready PDF and native Excel exports of complete Phase 3.6 report snapshots.

Excel uses the corrected Phase 3.5.2 OOXML writer, specifically with autoFilter
before mergeCells; text remains inline string to prevent spreadsheet formula injection.
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import os
import tempfile
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZIP_DEFLATED

from .business_reports import Report, UNIT_PLURALS
from .expense_reports import (_column, _num_cell, _sheet, _str_cell, _styles,
                              _validate_path, _money, _xml)
from .report_pdf_layout import MAX_REPORT_ROWS_PER_PAGE, fit_a4_columns, iter_row_chunks
from .report_export_preferences import investor_scope_text
from .sales_reporting import quantity_label


def _display(value,kind):
    if kind=='money':
        return _money(value or 0)
    if kind=='qty':
        d=Decimal(str(value or 0))
        val=format(d,'f')
        return val.rstrip('0').rstrip('.') if '.' in val else val
    if kind=='unit_qty':
        return ", ".join(
            f"{quantity_label(quantity)} {unit if quantity == 1 else UNIT_PLURALS.get(unit, unit)}"
            for unit, quantity in sorted((value or {}).items())
        ) or '0'
    if value is None:return ''
    return str(value)


def _filters_text(report):
    f=report.filters
    out=[]
    if f.get('date_from') or f.get('date_to'):
        out.append(f"Dates: {f.get('date_from') or 'Beginning'} to {f.get('date_to') or 'Present'}")
    if str(report.key).startswith('collective_'):
        out.append('Scope: Business records')
    elif report.key == 'expenses':
        out.append('Expense owner: ' + str(f.get('investor_id_label') or 'All owners'))
    else:
        out.append(investor_scope_text(f))
    for key,label in [('distributor_id','Distributor / Sold By'),('product_id','Product'),
                      ('model_id','Motorcycle'),('customer_id','Customer'),('supplier_id','Supplier' if str(report.key).startswith('collective_') else 'Factory'),
                      ('category_id','Expense category')]:
        if f.get(key):out.append(f"{label}: {f.get(key+'_label',f[key])}")
    return '  |  '.join(out) if out else 'All applicable filters'


def export_pdf(report:Report,path):
    """Export a minimalist, print-ready report with repeatable multipage tables."""
    target=_validate_path(path,'.pdf')
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.enums import TA_RIGHT
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, LongTable, TableStyle, PageBreak
        from reportlab.pdfbase.pdfmetrics import stringWidth
    except ImportError as exc:
        raise RuntimeError('PDF reports require ReportLab: python -m pip install reportlab') from exc

    # All report PDFs use standard A4. Choose portrait for compact tables and
    # landscape only when their measured content needs the additional width.
    left=13*mm; right=13*mm; top=18*mm; bottom=16*mm

    def content_width_specs(columns, rows):
        specs=[]
        for col in columns:
            key=col.key.lower(); label=col.title.lower()
            if col.kind=='money':
                low,high=23,30
            elif col.kind in ('qty','count'):
                low,high=14,20
            elif col.kind=='unit_qty':
                low,high=24,43
            elif key in ('date','timestamp') or 'date' in label or 'timestamp' in label:
                low,high=18,23
            elif any(token in key for token in ('reference','invoice','sku','adjustment_id')) or any(token in label for token in ('invoice','reference','sku','return no')):
                low,high=18,29
            elif any(token in key for token in ('description','remarks','reason','models')) or any(token in label for token in ('description','remarks','reason','motorcycles')):
                low,high=30,48
            elif any(token in key for token in ('customer','investor','product','supplier','category','factory')):
                low,high=23,39
            elif key=='unit' or label=='unit':
                low,high=12,17
            else:
                low,high=18,32
            samples=[col.title]
            samples.extend(_display(row.get(col.key),col.kind) for row in rows[:1000])
            measured=sorted(stringWidth(str(value or ''), 'Helvetica', 7.2) for value in samples)
            p90=measured[min(len(measured)-1, int((len(measured)-1)*0.90))]
            desired=max(stringWidth(col.title,'Helvetica-Bold',7.4),p90)+9
            specs.append((low*mm, high*mm, max(low*mm,min(high*mm,desired))))
        return specs

    width_specs=content_width_specs(report.columns,report.rows)
    page,widths,usable=fit_a4_columns(width_specs,left_margin=left,right_margin=right,mm=mm)
    wide=page[0]>page[1]

    colors_black=colors.HexColor('#111111')
    colors_gray=colors.HexColor('#666666')
    colors_line=colors.HexColor('#D7D7D7')
    colors_header=colors.HexColor('#EEEEEE')
    styles=getSampleStyleSheet()
    title=ParagraphStyle('BusinessReportReferenceTitle',parent=styles['Heading1'],fontName='Helvetica',
                         fontSize=19,leading=22,textColor=colors_black,spaceAfter=0)
    meta=ParagraphStyle('BusinessReportReferenceMeta',parent=styles['Normal'],fontName='Helvetica',
                        fontSize=8,leading=11,textColor=colors_gray,alignment=TA_RIGHT)
    company_style=ParagraphStyle('BusinessReportReferenceCompany',parent=styles['Normal'],fontName='Helvetica-Bold',
                                 fontSize=9,leading=12,textColor=colors_black)
    info=ParagraphStyle('BusinessReportReferenceInfo',parent=styles['Normal'],fontName='Helvetica',
                        fontSize=8,leading=11,textColor=colors_gray)
    cell=ParagraphStyle('BusinessReportReferenceCell',parent=styles['Normal'],fontName='Helvetica',
                        fontSize=7 if wide else 7.8,leading=9 if wide else 10,wordWrap='CJK',textColor=colors_black)
    header=ParagraphStyle('BusinessReportReferenceHeader',parent=cell,fontName='Helvetica-Bold',
                          fontSize=7.3 if wide else 8,textColor=colors_black)
    total=ParagraphStyle('BusinessReportReferenceTotal',parent=cell,fontName='Helvetica-Bold')

    def p(value,style=cell):
        return Paragraph(escape(str(value if value is not None else '')).replace('\n','<br/>'),style)

    doc=SimpleDocTemplate(str(target),pagesize=page,leftMargin=left,rightMargin=right,
                          topMargin=top,bottomMargin=bottom,title=report.title,author=report.company)
    header_meta=f'Generated: {escape(str(report.generated_at))}<br/>Matching records: {len(report.rows):,}'
    masthead=Table([[p(report.title,title),Paragraph(header_meta,meta)]],
                   colWidths=[usable*0.69,usable*0.31],hAlign='LEFT')
    masthead.setStyle(TableStyle([
        ('VALIGN',(0,0),(-1,-1),'BOTTOM'),('ALIGN',(1,0),(1,0),'RIGHT'),
        ('LINEBELOW',(0,0),(-1,-1),0.8,colors_black),
        ('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),0),
        ('TOPPADDING',(0,0),(-1,-1),0),('BOTTOMPADDING',(0,0),(-1,-1),7),
    ]))
    story=[masthead,Spacer(1,4*mm),p(report.company,company_style)]
    company_details = getattr(report, 'company_details', ())
    if company_details:
        story.append(p('  |  '.join(company_details),info))
    story.extend([p(_filters_text(report),info),p(report.note,info),Spacer(1,3*mm)])

    header_row=[p(col.title,header) for col in report.columns]

    # Keep the existing per-column totals; unrelated money columns are never combined.
    total_row=[p('FILTERED TOTAL',total)]
    for col in report.columns[1:]:
        if col.key in report.totals:
            total_row.append(p(_display(report.totals.get(col.key),col.kind),total))
        else:
            total_row.append('')

    data_rows=[]
    for row in report.rows:
        data_rows.append([p(_display(row.get(col.key),col.kind),cell) for col in report.columns])
    if not data_rows:
        data_rows=[[p('No matching transactions.',cell)]+['']*(len(report.columns)-1)]

    chunks=list(iter_row_chunks(data_rows,MAX_REPORT_ROWS_PER_PAGE))
    for chunk_index,chunk in enumerate(chunks):
        if chunk_index:
            story.append(PageBreak())
        table_data=[header_row]+chunk
        is_final=chunk_index==len(chunks)-1
        if is_final:
            table_data.append(total_row)
        table=LongTable(table_data,colWidths=widths,repeatRows=1,hAlign='LEFT',splitByRow=1)
        settings=[
            ('BACKGROUND',(0,0),(-1,0),colors_header),
            ('LINEABOVE',(0,0),(-1,0),0.8,colors_black),
            ('LINEBELOW',(0,0),(-1,0),0.8,colors_black),
            ('LINEBELOW',(0,1),(-1,-2 if is_final else -1),0.25,colors_line),
            ('VALIGN',(0,0),(-1,-1),'TOP'),
            ('TOPPADDING',(0,0),(-1,0),6),('BOTTOMPADDING',(0,0),(-1,0),6),
            ('TOPPADDING',(0,1),(-1,-1),4),('BOTTOMPADDING',(0,1),(-1,-1),4),
            ('LEFTPADDING',(0,0),(-1,-1),3),('RIGHTPADDING',(0,0),(-1,-1),3),
        ]
        if is_final:
            settings.extend([
                ('BACKGROUND',(0,-1),(-1,-1),colors.HexColor('#F2F2F2')),
                ('LINEABOVE',(0,-1),(-1,-1),0.8,colors_black),
            ])
        if not report.rows:
            settings.append(('SPAN',(0,1),(-1,1)))
        table.setStyle(TableStyle(settings))
        story.append(table)

    def footer(canvas,document):
        canvas.saveState()
        canvas.setStrokeColor(colors_line)
        canvas.setLineWidth(0.35)
        canvas.line(left,9*mm,page[0]-right,9*mm)
        canvas.setFont('Helvetica',7.5)
        canvas.setFillColor(colors_gray)
        canvas.drawString(left,5*mm,'Read-only business report  |  Amounts PKR; stock quantities may mix units')
        canvas.drawRightString(page[0]-right,5*mm,f'Page {document.page}')
        canvas.restoreState()

    def later_page(canvas,document):
        footer(canvas,document)
        canvas.saveState()
        canvas.setFont('Helvetica-Bold',8)
        canvas.setFillColor(colors_gray)
        canvas.drawString(left,page[1]-10*mm,report.title)
        canvas.setStrokeColor(colors_line)
        canvas.setLineWidth(0.35)
        canvas.line(left,page[1]-12*mm,page[0]-right,page[1]-12*mm)
        canvas.restoreState()

    doc.build(story,onFirstPage=footer,onLaterPages=later_page)
    return target


def _report_total_cell(row, column, field, totals, *, money_style=4):
    if field.key not in totals:
        return _str_cell(row, column, '')
    value = totals[field.key]
    if field.kind == 'money':
        return _num_cell(row, column, Decimal(int(value))/100, money_style)
    if field.kind in ('qty', 'count'):
        return _num_cell(row, column, Decimal(str(value)))
    return _str_cell(row, column, _display(value, field.kind))


def _make_xlsx(report,path):
    length=len(report.columns)
    bottom=_column(length)
    company_line = '  |  '.join((report.company, *getattr(report, 'company_details', ())))
    info=[
        [_str_cell(1,1,company_line,5)],
        [_str_cell(2,1,report.title,1)],
        [_str_cell(3,1,'Generated: '+report.generated_at,5)],
        [_str_cell(4,1,_filters_text(report),5)],
        [_str_cell(5,1,report.note,5)],
        [_str_cell(6,1,f'Matching records: {len(report.rows)}',5)],
        [],
        [_str_cell(8,i,col.title,2) for i,col in enumerate(report.columns,1)],
    ]
    for n,row in enumerate(report.rows,9):
        cells=[]
        for i,col in enumerate(report.columns,1):
            val=row.get(col.key)
            if col.kind=='money':
                cells.append(_num_cell(n,i,Decimal(int(val or 0))/100,3))
            elif col.kind in ('qty','count'):
                cells.append(_num_cell(n,i,Decimal(str(val or 0))))
            else:
                cells.append(_str_cell(n,i,_display(val,col.kind)))
        info.append(cells)
    total_row=len(info)+1
    info.append([_str_cell(total_row,1,'FILTERED TOTAL',6)]+[
        _report_total_cell(total_row,i,col,report.totals)
        for i,col in enumerate(report.columns[1:],2)])
    widths = []
    summary_width = 26
    for col in report.columns:
        width = max(14, min(45, len(col.title)*1.6+8))
        if col.kind == 'unit_qty':
            total_width = len(_display(report.totals.get(col.key), col.kind)) + 3
            row_width = max((len(_display(row.get(col.key), col.kind)) + 3 for row in report.rows), default=0)
            width = max(width, min(100, max(total_width, row_width)))
            summary_width = max(summary_width, min(100, total_width))
        widths.append(width)
    s1=_sheet(info,widths=widths,
              freeze_row=8,filter_range=f'A8:{bottom}{max(8,total_row-1)}',
              merge=[f'A{i}:{bottom}{i}' for i in (1,2,3,4,5,6)] if length>1 else None)
    summary=[[_str_cell(1,1,report.title+' - Summary',1)],
             [_str_cell(2,1,report.company + "  |  " + report.note,5)],
             [_str_cell(3,1,'Matching rows'),_num_cell(3,2,len(report.rows))],[],
             [_str_cell(5,1,'Metric',2),_str_cell(5,2,'Value',2)]]
    for col in report.columns:
        if col.key not in report.totals:continue
        n=len(summary)+1
        summary.append([_str_cell(n,1,col.title), _report_total_cell(n,2,col,report.totals,money_style=3)])
    s2=_sheet(summary,widths=[46,summary_width],freeze_row=5,merge=['A1:B1','A2:B2'])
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
<sheets><sheet name="Report" sheetId="1" r:id="rId1"/><sheet name="Summary" sheetId="2" r:id="rId2"/></sheets></workbook>''')
        z.writestr('xl/_rels/workbook.xml.rels','''<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>''')
        z.writestr('xl/styles.xml',_styles(align_left=True))
        z.writestr('xl/worksheets/sheet1.xml',s1)
        z.writestr('xl/worksheets/sheet2.xml',s2)


def export_xlsx(report:Report,path):
    target=_validate_path(path,'.xlsx')
    fd,tmp=tempfile.mkstemp(prefix='.business_report_',suffix='.xlsx',dir=target.parent)
    os.close(fd)
    try:
        _make_xlsx(report,tmp)
        with ZipFile(tmp) as z:
            if z.testzip() is not None:
                raise RuntimeError('Excel export archive checksum failed.')
        os.replace(tmp,target)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    return target
