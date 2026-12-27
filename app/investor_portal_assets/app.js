'use strict';
// Credentials and bearer token intentionally remain in memory. No persistent browser storage or URL tokens.
let token = null, view = null, currentTab = 'inventory';
let refreshTimer = null;
// An invitation URL may contain a non-secret shop identifier, never a session token.
const invitedShop = new URLSearchParams(window.location.search).get('shop');
const $ = id => document.getElementById(id);
if (invitedShop && /^[a-f0-9]{64}$/.test(invitedShop)) $('shop').value = invitedShop;
const money = paisa => 'Rs. ' + (Number(paisa || 0)/100).toLocaleString('en-PK',{minimumFractionDigits:2,maximumFractionDigits:2});
const quantity = n => String(n ?? '0');
function notify(s, bad=false){$('notice').textContent=s; $('notice').style.color=bad?'#aa3321':'#2c6c50';}
function fail(message){$('error').hidden=false;$('error').textContent=message;notify(message,true);}
function clearFail(){$('error').hidden=true;$('error').textContent='';}
async function api(path,opts={}){
  const headers={'Accept':'application/json', ...(opts.body?{'Content-Type':'application/json'}:{})};
  if(token) headers.Authorization='Bearer '+token;
  const response=await fetch(path,{method:opts.body?'POST':'GET',headers,body:opts.body?JSON.stringify(opts.body):undefined,cache:'no-store',credentials:'omit'});
  const data=await response.json().catch(()=>({}));
  if(!response.ok){if(response.status===401 && token){signOutLocal();throw Error('Session expired. Please sign in again.');}throw Error(data.error||'Request failed.');}
  return data;
}
function signOutLocal(){token=null;view=null;clearInterval(refreshTimer);refreshTimer=null;$('app').hidden=true;$('signin').hidden=false;$('account-header').hidden=true;$('password').value='';$('old-pass').value='';$('new-pass').value='';}
$('login-form').addEventListener('submit',async e=>{
 e.preventDefault();const button=$('login-button');button.disabled=true;notify('Signing in…');
 try{
   const result=await api('/api/v1/investor/login',{body:{shop_id:$('shop').value.trim(),username:$('username').value.trim(),password:$('password').value}});
   token=result.access_token;$('password').value='';
   await loadData();$('signin').hidden=true;$('app').hidden=false;$('account-header').hidden=false;
   refreshTimer=setInterval(()=>loadData().catch(err=>notify('Refresh failed: '+err.message,true)),300000);
   notify('Signed in. Investor data is read-only.');
 }catch(err){signOutLocal();notify(err.message,true);}finally{button.disabled=false;}
});
$('signout').addEventListener('click',async()=>{try{if(token)await api('/api/v1/investor/logout',{body:{}});}catch(_){}signOutLocal();notify('Signed out.');});
$('refresh').addEventListener('click',()=>loadData().then(()=>notify('Latest synchronized snapshot loaded.')).catch(err=>fail(err.message)));
$('password-form').addEventListener('submit',async e=>{
 e.preventDefault();try{await api('/api/v1/investor/change-password',{body:{current_password:$('old-pass').value,new_password:$('new-pass').value}});signOutLocal();notify('Password changed. Sign in again.');}catch(err){fail(err.message);}
});
async function loadData(){const result=await api('/api/v1/investor/me');view=result;clearFail();$('account-name').textContent=result.investor.investor_name||'Investor';$('heading').textContent='Hello, '+(result.investor.investor_name||'Investor');$('sync-info').textContent='Last successful shop sync: '+(result.last_synced_at||'Never')+' · Updates may be up to 5 minutes behind.';renderMetrics();renderTab();}
function renderMetrics(){const i=view.investor,m=i.metrics||{};const cards=[
 ['My available stock',quantity(m.available_qty)],['My stock value',money(m.stock_value_paisa)],
 ['My sales (net)',money(m.sales_revenue_after_credits_paisa)],['My gross profit after actual purchase cost',money(m.gross_profit_paisa)],
 ['My purchase value',money(m.net_purchase_value_paisa)],['My customer outstanding',money(m.customer_outstanding_paisa)],
 ['My payments collected',money(m.customer_collected_paisa)],['Quantity sold',quantity(m.quantity_sold)]
 ];const panel=$('stats');panel.replaceChildren();for(const [label,value] of cards){const div=document.createElement('div');div.className='metric';const a=document.createElement('span');a.textContent=label;const b=document.createElement('strong');b.textContent=value;div.append(a,b);panel.append(div);}}
function currentRows(){const i=view.investor,f=view.collective_factory||{};const from=$('date-from').value,to=$('date-to').value;
 const filter=(rows,key,month=false)=>rows.filter(r=>{const date=String(r[key]||'');return (!from||date>=from.slice(0,month?7:10))&&(!to||date<=to.slice(0,month?7:10));});
 switch(currentTab){
 case 'inventory':return {title:'My current inventory',heads:['SKU','Product','Unit','Available','Defective','Value'],rows:(i.inventory||[]).map(r=>[r.sku,r.product_name,r.unit,quantity(r.available_qty),quantity(r.defective_qty),money(r.stock_value_paisa)]),note:'Current stock snapshot; date filters do not reconstruct historical inventory.'};
 case 'sales':return {title:'My recent sales',heads:['Sale date','Invoice','Customer','Product','Quantity','My revenue'],rows:filter(i.recent_sales||[],'actual_sale_date').map(r=>[r.actual_sale_date,r.invoice_number,r.customer,r.product,quantity(r.quantity),money(r.net_sales_revenue_paisa)]),note:'Latest 50 allocated sale lines only; values before subsequently issued credit notes.'};
 case 'receivables':return {title:'My customer balances',heads:['Sale date','Invoice','Customer','Receivable','Paid','Outstanding'],rows:filter(i.recent_invoice_receivables||[],'actual_sale_date').map(r=>[r.actual_sale_date,r.invoice_number,r.customer,money(r.net_receivable_paisa),money(r.amount_paid_paisa),money(r.outstanding_amount_paisa)]),note:'Latest 100 invoices only; current balances (not historical balances), regardless of selected date.'};
 case 'monthly':return {title:'Monthly sales performance',heads:['Month','Invoices','Revenue'],rows:filter(i.monthly_sales_before_credits||[],'month',true).map(r=>[r.month,r.invoice_count,money(r.allocated_sales_before_credits_paisa)]),note:'Up to 24 months. Revenue is before later credit notes.'};
 default:{const labels=[['gross_purchase_value_paisa','Factory purchases'],['purchase_returns_paisa','Factory returns'],['net_purchase_value_paisa','Net factory purchases'],['total_factory_payments_paisa','Factory payments'],['remaining_to_pay_paisa','Factory balance due'],['factory_credit_paisa','Factory credit']];return {title:'Collective factory information',heads:['Measure','Total'],rows:labels.filter(([k])=>k in f).map(([k,label])=>[label,money(f[k])]),note:'Shared factory totals visible to all investors. No investor-wise factory payment allocation. Current snapshot only.'};}
 }
}
function renderTab(){if(!view)return;const model=currentRows();$('report-title').textContent=model.title;$('report-note').textContent=model.note;const thead=$('table-head'),body=$('table-body');thead.replaceChildren();body.replaceChildren();const tr=document.createElement('tr');for(const head of model.heads){const th=document.createElement('th');th.textContent=head;tr.appendChild(th)}thead.append(tr);for(const row of model.rows){const tr=document.createElement('tr');for(const value of row){const td=document.createElement('td');td.textContent=String(value??'');tr.appendChild(td);}body.append(tr);}if(!model.rows.length){const tr=document.createElement('tr'),td=document.createElement('td');td.colSpan=model.heads.length;td.textContent='No matching records in the latest synchronized snapshot.';tr.append(td);body.append(tr);}$('row-summary').textContent=model.rows.length+' rows · '+model.note;}
document.querySelectorAll('.tabs button').forEach(b=>b.addEventListener('click',()=>{currentTab=b.dataset.tab;document.querySelectorAll('.tabs button').forEach(c=>c.classList.toggle('selected',c===b));renderTab();}));
for(const id of ['date-from','date-to'])$(id).addEventListener('change',()=>{if(!view)return;clearFail();if($('date-from').value&&$('date-to').value&&$('date-from').value>$('date-to').value){fail('From date must not be after To date.');return;}renderTab();});
$('clear-dates').addEventListener('click',()=>{$('date-from').value='';$('date-to').value='';clearFail();renderTab();});
async function download(kind){if(!token)return;const from=$('date-from').value,to=$('date-to').value;if(from&&to&&from>to){fail('From date must not be after To date.');return;}const q=new URLSearchParams({report:currentTab,format:kind});if(from)q.set('from',from);if(to)q.set('to',to);
 try{const response=await fetch('/api/v1/investor/export?'+q.toString(),{headers:{Authorization:'Bearer '+token},cache:'no-store',credentials:'omit'});if(!response.ok){let data=await response.json().catch(()=>({}));throw Error(data.error||'Export failed.');}const blob=await response.blob();const url=URL.createObjectURL(blob);const anchor=document.createElement('a');anchor.href=url;anchor.download='Investor_'+currentTab+'.'+kind;document.body.append(anchor);anchor.click();anchor.remove();setTimeout(()=>URL.revokeObjectURL(url),20000);notify('Saved '+kind.toUpperCase()+' report.');}catch(err){fail(err.message);}}
$('pdf').addEventListener('click',()=>download('pdf'));
$('excel').addEventListener('click',()=>download('xlsx'));
