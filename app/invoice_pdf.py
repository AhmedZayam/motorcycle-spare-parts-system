"""Create customer-facing A4 and 80mm thermal PDFs from immutable invoice snapshots.

ReportLab is an optional runtime dependency installed by `pip install reportlab`.
Investor identity, purchase cost and profit are NEVER printed on customer invoices.
"""
from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

from scripts.money import format_pkr
from .business_profile import business_name, contact_lines
from .sales import invoice_detail
from .sales_reporting import quantity_label
from .runtime_paths import bundle_root, user_data_dir
from decimal import Decimal


def _lib():
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.lib.colors import HexColor, black
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, LongTable, TableStyle, Image, HRFlowable
        from reportlab.pdfgen import canvas
        from reportlab.lib.utils import ImageReader
    except ImportError as exc:
        raise RuntimeError("PDF invoice printing needs ReportLab. Run: python -m pip install reportlab") from exc
    return locals()


def _logo_file(company):
    name = (company.get("logo_path") or "").strip()
    if not name:
        return None
    candidate = Path(name).expanduser()
    if not candidate.is_absolute():
        user_candidate = user_data_dir() / candidate
        bundle_candidate = bundle_root() / candidate
        candidate = user_candidate if user_candidate.is_file() else bundle_candidate
    if candidate.is_file() and candidate.suffix.lower() in (".png", ".jpg", ".jpeg"):
        return candidate
    return None


def _txt(value):
    return str(value if value is not None else "").strip()


def _model(item):
    return " ".join(str(x).strip() for x in (item.get('motorcycle_make_snapshot'),item.get('motorcycle_model_snapshot')) if x) + (
        f" ({item['motorcycle_year_snapshot']})" if item.get('motorcycle_year_snapshot') else "")


def render_invoice(conn, sale_id: str, out_path, *, paper='A4'):
    """Render without modifying accounting data; return the created PDF path."""
    lib=_lib()
    data=invoice_detail(conn,sale_id)
    sale=data['sale']; company=data['company']; items=data['items']
    if paper not in ('A4','THERMAL_80MM'):
        raise ValueError("Choose A4 or THERMAL_80MM.")
    path=Path(out_path).expanduser().resolve()
    if path.suffix.lower()!='.pdf':
        raise ValueError("Invoice output must be a .pdf file.")
    path.parent.mkdir(parents=True,exist_ok=True)
    if paper=='A4': _render_a4(lib,data,path)
    else: _render_thermal(lib,data,path)
    return path


def render_collective_invoice(conn, sale_id: str, out_path, *, paper='A4'):
    """Render a Collective Edition invoice with its immutable Sold By snapshot."""
    from .collective_sales import invoice_detail as collective_invoice_detail
    lib = _lib()
    data = collective_invoice_detail(conn, sale_id)
    data["collective_payment_display"] = True
    if paper not in ('A4', 'THERMAL_80MM'):
        raise ValueError("Choose A4 or THERMAL_80MM.")
    path = Path(out_path).expanduser().resolve()
    if path.suffix.lower() != '.pdf':
        raise ValueError("Invoice output must be a .pdf file.")
    path.parent.mkdir(parents=True, exist_ok=True)
    if paper == 'A4':
        _render_a4(lib, data, path)
    else:
        _render_thermal(lib, data, path)
    return path


def _payment_display(data):
    paid = int(data["paid_paisa"])
    outstanding = int(data["outstanding_paisa"])
    if data.get("collective_payment_display"):
        if data["sale"]["status"] == "CANCELLED":
            status = "Cancelled"
        elif outstanding <= 0:
            status = "Paid in full" if paid else "No payment due"
        else:
            status = "Partially paid" if paid else "Not paid"
        return "Amount paid", "Amount pending", status
    status = "Paid in full" if outstanding <= 0 else "Partially paid" if paid else "Unpaid"
    return "Received", "Outstanding", status


def _render_a4(lib,data,path):
    """Render the reference-inspired, multipage A4 invoice."""
    A4=lib['A4']; mm=lib['mm']; Paragraph=lib['Paragraph']; Table=lib['Table']; LongTable=lib['LongTable']; Spacer=lib['Spacer']
    get_styles=lib['getSampleStyleSheet']; Style=lib['ParagraphStyle']; TableStyle=lib['TableStyle']; Color=lib['HexColor']
    Simple=lib['SimpleDocTemplate']; Image=lib['Image']; black=lib['black']
    sale=data['sale']; company=data['company']; items=data['items']
    styles=get_styles()

    title=Style('InvoiceReferenceTitle',parent=styles['Heading1'],fontName='Helvetica',
                fontSize=29,leading=32,textColor=Color('#111111'),spaceAfter=0)
    meta=Style('InvoiceReferenceMeta',parent=styles['Normal'],fontName='Helvetica',
               fontSize=8.5,leading=12,textColor=Color('#222222'),alignment=2)
    section=Style('InvoiceReferenceSection',parent=styles['Normal'],fontName='Helvetica-Bold',
                  fontSize=9,leading=11,textColor=Color('#111111'))
    body=Style('InvoiceReferenceBody',parent=styles['Normal'],fontName='Helvetica',
               fontSize=8.5,leading=12,textColor=Color('#222222'))
    body_bold=Style('InvoiceReferenceBodyBold',parent=body,fontName='Helvetica-Bold')
    tiny=Style('InvoiceReferenceTiny',parent=body,fontSize=7.5,leading=10,textColor=Color('#555555'))
    th=Style('InvoiceReferenceTableHeader',parent=body,fontName='Helvetica-Bold',
             fontSize=8,leading=10,textColor=Color('#111111'))
    th_right=Style('InvoiceReferenceTableHeaderRight',parent=th,alignment=2)
    cell=Style('InvoiceReferenceCell',parent=body,fontSize=7.8,leading=10.2,wordWrap='CJK')
    cell_right=Style('InvoiceReferenceCellRight',parent=cell,alignment=2)
    total_label=Style('InvoiceReferenceTotalLabel',parent=body,fontSize=8.5,leading=11)
    total_value=Style('InvoiceReferenceTotalValue',parent=total_label,alignment=2)
    grand_label=Style('InvoiceReferenceGrandLabel',parent=total_label,fontName='Helvetica-Bold')
    grand_value=Style('InvoiceReferenceGrandValue',parent=total_value,fontName='Helvetica-Bold')

    def p(value,style=body):
        return Paragraph(escape(_txt(value)).replace('\n','<br/>'),style)

    name = business_name(company)
    doc=Simple(str(path),pagesize=A4,rightMargin=17*mm,leftMargin=17*mm,
               topMargin=13*mm,bottomMargin=18*mm,title=f"Invoice {_txt(sale['invoice_number'])}",
               author=name)

    invoice_no=escape(_txt(sale.get('invoice_number')))
    issued=escape(_txt(sale.get('actual_sale_date')))
    entered=escape(_txt(sale.get('entry_timestamp',''))[:19].replace('T',' '))
    meta_text=f'<b>Invoice No.</b>  {invoice_no}<br/><b>Issued:</b>  {issued}'
    if entered:
        meta_text += f'<br/><font color="#666666">Entered: {entered}</font>'
    if sale.get('status')=='CANCELLED':
        meta_text += '<br/><b>CANCELLED</b>'
    top=Table([[Paragraph('INVOICE',title),Paragraph(meta_text,meta)]],
              colWidths=[104*mm,72*mm],hAlign='LEFT')
    top.setStyle(TableStyle([
        ('VALIGN',(0,0),(-1,-1),'BOTTOM'),('ALIGN',(1,0),(1,0),'RIGHT'),
        ('LINEBELOW',(0,0),(-1,-1),0.8,black),
        ('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),0),
        ('TOPPADDING',(0,0),(-1,-1),0),('BOTTOMPADDING',(0,0),(-1,-1),8),
    ]))

    # Customer and company blocks mirror the two-column information area in the reference.
    customer_primary=sale.get('customer_shop_snapshot') or sale.get('customer_name_snapshot') or 'Walk-in Customer'
    bill_lines=[p(customer_primary,body_bold)]
    if sale.get('customer_shop_snapshot') and sale.get('customer_name_snapshot'):
        bill_lines.append(p(sale['customer_name_snapshot'],body))
    for value in (sale.get('customer_phone_snapshot'),sale.get('customer_address_snapshot')):
        if value: bill_lines.append(p(value,body))

    company_lines=[p(name,body_bold), *(p(value,body) for value in contact_lines(company))]
    logo=_logo_file(company)
    if logo:
        try:
            lib['ImageReader'](str(logo)).getSize()
            logo_image=Image(str(logo),width=16*mm,height=14*mm,kind='proportional')
            sent_content=Table([[logo_image,company_lines]],colWidths=[18*mm,62*mm],hAlign='LEFT')
            sent_content.setStyle(TableStyle([
                ('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),0),
                ('RIGHTPADDING',(0,0),(-1,-1),2),('TOPPADDING',(0,0),(-1,-1),0),
                ('BOTTOMPADDING',(0,0),(-1,-1),0),
            ]))
        except Exception:
            sent_content=company_lines
    else:
        sent_content=company_lines

    parties=Table([
        [p('BILLED TO',section),p('SENT BY',section)],
        [bill_lines,sent_content],
    ],colWidths=[88*mm,88*mm],hAlign='LEFT')
    parties.setStyle(TableStyle([
        ('VALIGN',(0,0),(-1,-1),'TOP'),
        ('LINEBELOW',(0,0),(-1,0),0.75,black),
        ('LINEBELOW',(0,1),(-1,1),0.25,Color('#D7D7D7')),
        ('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),8),
        ('TOPPADDING',(0,0),(-1,0),6),('BOTTOMPADDING',(0,0),(-1,0),5),
        ('TOPPADDING',(0,1),(-1,1),6),('BOTTOMPADDING',(0,1),(-1,1),8),
    ]))

    sold_by_block = None
    if sale.get('distributor_name_snapshot'):
        sold_by_lines = [p(sale.get('distributor_name_snapshot'), body_bold)]
        if sale.get('distributor_mobile_snapshot'):
            sold_by_lines.append(p('Mobile: ' + _txt(sale.get('distributor_mobile_snapshot')), body))
        if sale.get('distributor_contact_person_snapshot'):
            sold_by_lines.append(p('Contact: ' + _txt(sale.get('distributor_contact_person_snapshot')), body))
        if sale.get('distributor_address_snapshot'):
            sold_by_lines.append(p(_txt(sale.get('distributor_address_snapshot')), body))
        sold_by_block = Table([[p('SOLD BY', section), sold_by_lines]],
                              colWidths=[25*mm,151*mm], hAlign='LEFT')
        sold_by_block.setStyle(TableStyle([
            ('VALIGN',(0,0),(-1,-1),'TOP'),
            ('LINEABOVE',(0,0),(-1,0),0.35,Color('#D7D7D7')),
            ('LINEBELOW',(0,0),(-1,0),0.35,Color('#D7D7D7')),
            ('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),5),
            ('TOPPADDING',(0,0),(-1,-1),5),('BOTTOMPADDING',(0,0),(-1,-1),5),
        ]))

    rows=[[p('ITEM DESCRIPTION',th),p('MOTORCYCLE',th),p('QTY',th_right),
           p('UNIT PRICE',th_right),p('DISCOUNT',th_right),p('TOTAL',th_right)]]
    for item in items:
        description='\n'.join(x for x in (
            _txt(item.get('product_name_snapshot')),
            _txt(item.get('sku_snapshot')),
            ('Unit: '+_txt(item.get('unit_name_snapshot'))) if item.get('unit_name_snapshot') else '') if x)
        rows.append([
            p(description,cell),p(_model(item) or '-',cell),
            p(str(item.get('quantity','')),cell_right),
            p(format_pkr(item['selling_price_per_unit_paisa']),cell_right),
            p(format_pkr(item['item_discount_amount_paisa']),cell_right),
            p(format_pkr(item['line_net_before_invoice_discount_paisa']),cell_right),
        ])
    if not items:
        rows.append([p('No invoice items.',cell)]+['']*5)
    widths=[50*mm,35*mm,14*mm,27*mm,24*mm,26*mm]
    item_table=LongTable(rows,colWidths=widths,repeatRows=1,hAlign='LEFT')
    item_table.setStyle(TableStyle([
        ('LINEABOVE',(0,0),(-1,0),0.85,black),('LINEBELOW',(0,0),(-1,0),0.85,black),
        ('LINEBELOW',(0,1),(-1,-1),0.25,Color('#E0E0E0')),
        ('VALIGN',(0,0),(-1,-1),'TOP'),
        ('ALIGN',(2,0),(-1,-1),'RIGHT'),
        ('LEFTPADDING',(0,0),(-1,-1),2),('RIGHTPADDING',(0,0),(-1,-1),3),
        ('TOPPADDING',(0,0),(-1,0),6),('BOTTOMPADDING',(0,0),(-1,0),6),
        ('TOPPADDING',(0,1),(-1,-1),5),('BOTTOMPADDING',(0,1),(-1,-1),5),
    ]))

    sold_qty=sum((Decimal(str(i['quantity'])) for i in items),Decimal(0))
    paid_label, due_label, payment_status = _payment_display(data)
    payment_lines=[p('PAYMENT DETAILS',section),
                   p(paid_label + ': ' + format_pkr(data['paid_paisa']),body),
                   p(due_label + ': ' + format_pkr(data['outstanding_paisa']),body_bold),
                   p('Status: '+payment_status,body),
                   p('Sale type: '+_txt(sale.get('sale_type','')).replace('_',' '),tiny),
                   p('All amounts in PKR.',tiny)]
    if sale.get('remarks'):
        payment_lines.extend([Spacer(1,3),p('Remarks: '+_txt(sale['remarks']),tiny)])

    money_rows=[('Subtotal',sale['subtotal_paisa']),
                ('Item discounts',-int(sale['item_discount_total_paisa'])),
                ('Invoice discount',-int(sale['invoice_discount_total_paisa'])),
                ('Taxable value',sale['taxable_amount_paisa']),
                (f"Tax ({sale['tax_percentage']}%)",sale['tax_amount_paisa']),
                ('GRAND TOTAL',sale['grand_total_paisa'])]
    totals_rows=[]
    for index,(label,value) in enumerate(money_rows):
        is_grand=index==len(money_rows)-1
        totals_rows.append([
            p(label,grand_label if is_grand else total_label),
            p(('-' if int(value)<0 else '')+format_pkr(abs(int(value))),grand_value if is_grand else total_value),
        ])
    totals=Table(totals_rows,colWidths=[52*mm,34*mm],hAlign='RIGHT')
    totals.setStyle(TableStyle([
        ('ALIGN',(1,0),(1,-1),'RIGHT'),('VALIGN',(0,0),(-1,-1),'MIDDLE'),
        ('LINEABOVE',(0,-1),(-1,-1),0.9,black),('LINEBELOW',(0,-1),(-1,-1),0.9,black),
        ('BACKGROUND',(0,-1),(-1,-1),Color('#F2F2F2')),
        ('LEFTPADDING',(0,0),(-1,-1),5),('RIGHTPADDING',(0,0),(-1,-1),5),
        ('TOPPADDING',(0,0),(-1,-1),4),('BOTTOMPADDING',(0,0),(-1,-1),4),
    ]))
    bottom=Table([[payment_lines,totals]],colWidths=[88*mm,88*mm],hAlign='LEFT')
    bottom.setStyle(TableStyle([
        ('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),0),
        ('RIGHTPADDING',(0,0),(-1,-1),0),('TOPPADDING',(0,0),(-1,-1),0),
        ('BOTTOMPADDING',(0,0),(-1,-1),0),
    ]))

    story=[top,Spacer(1,8*mm),parties]
    if sold_by_block is not None:
        story.extend([Spacer(1,2*mm),sold_by_block])
    story.extend([Spacer(1,7*mm),item_table,
           Spacer(1,3*mm),p(f'Product lines: {len(items)}  |  Total quantity sold: {quantity_label(sold_qty)} (mixed units)',tiny),
           Spacer(1,7*mm),bottom,Spacer(1,9*mm),
           Paragraph('Thank you for your business!',Style('InvoiceThankYou',parent=tiny,alignment=1,fontSize=9,textColor=Color('#888888')))])

    def footer(canvas,document):
        canvas.saveState()
        canvas.setStrokeColor(Color('#D0D0D0'))
        canvas.setLineWidth(0.35)
        canvas.line(17*mm,13*mm,A4[0]-17*mm,13*mm)
        canvas.setFont('Helvetica',7.5)
        canvas.setFillColor(Color('#666666'))
        footer_text = f"{name}  |  All amounts in PKR"
        footer_width = canvas.stringWidth(footer_text, "Helvetica", 7.5)
        canvas.setFont("Helvetica", 7.5 * min(1, (A4[0] - 57*mm) / footer_width))
        canvas.drawString(17*mm,8*mm,footer_text)
        canvas.setFont("Helvetica", 7.5)
        canvas.drawRightString(A4[0]-17*mm,8*mm,f'Page {document.page}')
        canvas.restoreState()

    doc.build(story,onFirstPage=footer,onLaterPages=footer)


def _render_thermal(lib, data, path):
    """Measure all receipt blocks before drawing them on an 80 mm roll."""
    mm, Style = lib["mm"], lib["ParagraphStyle"]
    Table, TableStyle = lib["Table"], lib["TableStyle"]
    Spacer, HRFlowable = lib["Spacer"], lib["HRFlowable"]
    sale, company, items = data["sale"], data["company"], data["items"]
    width, margin = 80 * mm, 4 * mm
    printable = width - 2 * margin
    name = business_name(company)

    body = Style("ReceiptBody", fontName="Helvetica", fontSize=8.2, leading=11.4, wordWrap="CJK")
    bold = Style("ReceiptBold", parent=body, fontName="Helvetica-Bold")
    quiet = Style("ReceiptQuiet", parent=body, fontSize=7.6, leading=11)
    center = Style("ReceiptCenter", parent=quiet, alignment=1)
    brand = Style("ReceiptBusiness", parent=bold, fontSize=11, leading=16.5, alignment=1)
    title = Style("ReceiptTitle", parent=bold, fontSize=9.6, leading=13.7, alignment=1)
    right = Style("ReceiptRight", parent=body, alignment=2)
    right_bold = Style("ReceiptRightBold", parent=bold, alignment=2)
    gray = lib["HexColor"]("#888888")
    blocks = []

    def p(value, style=body):
        return lib["Paragraph"](escape(_txt(value)).replace("\n", "<br/>"), style)

    def add(value, style=body):
        blocks.append(p(value, style))

    def pair(label, value, *, strong=False, grand=False):
        row = Table([[p(label, bold if strong else body), p(value, right_bold if strong else right)]],
                    colWidths=[printable * 0.53, printable * 0.47])
        row.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (0, 0), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4 if grand else 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4 if grand else 0),
        ]))
        if grand:
            row.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), lib["HexColor"]("#EEEEEE")),
                ("LINEABOVE", (0, 0), (-1, -1), 0.55, gray),
                ("LINEBELOW", (0, 0), (-1, -1), 0.55, gray),
            ]))
        blocks.append(row)

    def divider(*, light=False):
        gap = 3.5 if light else 5
        blocks.extend((Spacer(1, gap), HRFlowable(width="100%", thickness=0.25 if light else 0.5,
                                                 color=gray, spaceBefore=0, spaceAfter=0),
                       Spacer(1, gap)))

    def section(heading):
        divider()
        add(heading, bold)
        blocks.append(Spacer(1, 2))

    logo = _logo_file(company)
    if logo:
        try:
            # Validate before layout so a moved or unreadable logo cannot break printing.
            lib["ImageReader"](str(logo)).getSize()
            image = lib["Image"](str(logo), width=20 * mm, height=14 * mm, kind="proportional")
            image.hAlign = "CENTER"
            blocks.extend((image, Spacer(1, 3)))
        except (OSError, ValueError):
            pass
    add(name, brand)
    for line in contact_lines(company):
        add(line, center)
    divider()
    add("SALES INVOICE" + (" - CANCELLED" if sale["status"] == "CANCELLED" else ""), title)
    blocks.append(Spacer(1, 3))
    pair("Invoice No.", sale["invoice_number"])
    pair("Sale date", sale["actual_sale_date"])
    pair("Sale type", sale["sale_type"].replace("_", " "))

    section("BILLED TO")
    shop = sale.get("customer_shop_snapshot")
    customer = sale.get("customer_name_snapshot")
    add(shop or customer or "Walk-in Customer", bold)
    if shop and customer:
        add(customer)
    if sale.get("customer_phone_snapshot"):
        add("Phone: " + sale["customer_phone_snapshot"])
    if sale.get("customer_address_snapshot"):
        add(sale["customer_address_snapshot"])

    if sale.get("distributor_name_snapshot"):
        section("SOLD BY")
        add(sale["distributor_name_snapshot"], bold)
        for key, prefix in (("mobile", "Mobile: "), ("contact_person", "Contact: "), ("address", "")):
            value = sale.get(f"distributor_{key}_snapshot")
            if value:
                add(prefix + value)

    section("ITEM DETAILS")
    for number, item in enumerate(items, start=1):
        if number > 1:
            divider(light=True)
        add(f"{number}. {item['product_name_snapshot']}", bold)
        if item.get("sku_snapshot"):
            add("SKU / Product Code: " + item["sku_snapshot"], quiet)
        if model := _model(item):
            add("Motorcycle: " + model, quiet)
        pair(f"Qty: {quantity_label(item['quantity'])} {item['unit_name_snapshot']}",
             "@ " + format_pkr(item["selling_price_per_unit_paisa"]))
        if item["item_discount_amount_paisa"]:
            pair("Item discount", format_pkr(item["item_discount_amount_paisa"]))
        pair("Line total", format_pkr(item["line_net_before_invoice_discount_paisa"]), strong=True)
    if not items:
        add("No invoice items.", quiet)

    divider()
    sold_qty = sum((Decimal(str(item["quantity"])) for item in items), Decimal(0))
    pair("Product lines", str(len(items)))
    units = {_txt(item["unit_name_snapshot"]).casefold() for item in items}
    suffix = " (mixed units)" if len(units) > 1 else ""
    pair("Total quantity", quantity_label(sold_qty) + suffix)

    divider()
    for label, amount in (
        ("Subtotal", sale["subtotal_paisa"]),
        ("Item discounts", -int(sale["item_discount_total_paisa"])),
        ("Invoice discount", -int(sale["invoice_discount_total_paisa"])),
        ("Taxable value", sale["taxable_amount_paisa"]),
        (f"Tax ({sale['tax_percentage']}%)", sale["tax_amount_paisa"]),
    ):
        value = int(amount)
        pair(label, ("-" if value < 0 else "") + format_pkr(abs(value)))
    blocks.append(Spacer(1, 3))
    pair("GRAND TOTAL", format_pkr(sale["grand_total_paisa"]), strong=True, grand=True)

    section("PAYMENT DETAILS")
    paid_label, due_label, status = _payment_display(data)
    if not data.get("collective_payment_display"):
        paid_label = "Payment received"
    pair(paid_label, format_pkr(data["paid_paisa"]))
    pair(due_label, format_pkr(data["outstanding_paisa"]), strong=True)
    pair("Status", status)
    if sale.get("remarks"):
        section("REMARKS")
        add(sale["remarks"], quiet)
    divider()
    add("All amounts in PKR.", center)
    add("Thank you for your business!", Style("ReceiptThanks", parent=center, fontName="Helvetica-Bold"))

    sizes = [block.wrap(printable, 100000) for block in blocks]
    height = max(85 * mm, sum(block_height for _, block_height in sizes) + 2 * margin)
    pdf = lib["canvas"].Canvas(str(path), pagesize=(width, height), pageCompression=1)
    pdf.setTitle("Invoice " + sale["invoice_number"] + " (80mm)")
    pdf.setAuthor(name)
    y = height - margin
    for block, (block_width, block_height) in zip(blocks, sizes):
        y -= block_height
        x = margin + (printable - block_width) / 2 if getattr(block, "hAlign", "") == "CENTER" else margin
        block.drawOn(pdf, x, y)
    pdf.showPage()
    pdf.save()
