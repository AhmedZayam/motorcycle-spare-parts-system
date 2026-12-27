from app.workspace_ui import UR,mask_path,shape_mask
for text in set(UR.values())|{'اردو'}:
    for width in {560 if len(text)>55 else 310,215,175,80,380}:
        if width==80 and text!='اردو':continue
        if width==175 and text not in [UR[k] for k in ('Dashboard','Sales & Payments','Inventory','Business profile','Data','Data (Locked)','Distributors / Customers','Reports','Details')]:continue
        p=mask_path(text,width)
        p.parent.mkdir(exist_ok=True)
        shape_mask(text,22,width).save(p)
