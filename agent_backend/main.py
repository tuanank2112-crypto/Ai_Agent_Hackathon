# agent_backend/main.py
from fastapi import FastAPI, HTTPException, status, UploadFile, File, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import Optional, List
import os
import sys
import datetime
import httpx
import asyncio
import json

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# Import Gemini generator
from agent_backend.llm import generate_response

app = FastAPI(title="Bank A CRM AI Agent Orchestrator", version="1.0.0")

# Enable CORS for frontend integration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Audit log path
AUDIT_LOG_PATH = os.path.join(os.path.dirname(__file__), "audit.log")

class ChatRequest(BaseModel):
    message: str
    customer_id: Optional[str] = None
    rm_name: str = "Nguyễn Phương Linh"

# Global helper to write audit logs
def log_audit(rm_name: str, action: str, details: str):
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log_entry = f"[{timestamp}] RM: {rm_name} | Action: {action} | Details: {details}\n"
    with open(AUDIT_LOG_PATH, "a", encoding="utf-8") as f:
        f.write(log_entry)

@app.get("/api/audit-logs")
def get_audit_logs():
    """
    Expose audit logs to the UI for trace review.
    """
    if not os.path.exists(AUDIT_LOG_PATH):
        return []
    with open(AUDIT_LOG_PATH, "r", encoding="utf-8") as f:
        lines = f.readlines()
    return [line.strip() for line in lines[-20:]] # Return last 20 logs

def get_record_name(c):
    for key in ["name", "Tên bệnh nhân", "Họ và tên", "Tên", "Tên khách hàng", "patient_name", "Khách hàng", "Họ tên"]:
        if key in c:
            return str(c[key])
    return ""

def get_record_id(c):
    for key in ["id", "customer_id", "Mã bệnh nhân", "Mã khách hàng", "mã", "Mã", "patient_id", "Mã BN", "Mã số"]:
        if key in c:
            return str(c[key])
    return None

@app.post("/api/chat")
async def chat_endpoint(request: ChatRequest):
    user_msg = request.message
    rm_name = request.rm_name
    prompt_lower = user_msg.lower()
    
    trace_logs = []
    crm_context = ""
    
    # Dynamic Customer Name Matching
    customers = []
    try:
        async with httpx.AsyncClient() as client:
            db_resp = await client.get("http://127.0.0.1:8001/api/database")
            if db_resp.status_code == 200:
                db_data = db_resp.json()
                if isinstance(db_data, list):
                    customers = db_data
                elif isinstance(db_data, dict):
                    if "customers" in db_data:
                        customers = db_data["customers"]
                    else:
                        for val in db_data.values():
                            if isinstance(val, list):
                                customers.extend(val)
    except Exception as e:
        trace_logs.append(f"Error fetching live customers for matching: {e}")

    matched_customer_id = None
    matched_customer_name = None
    for c in customers:
        cname = get_record_name(c)
        if not cname:
            continue
        cname_lower = cname.lower()
        if cname_lower in prompt_lower or (len(cname_lower.split()) > 1 and cname_lower.split()[-1] in prompt_lower):
            matched_customer_id = get_record_id(c)
            matched_customer_name = cname
            break
    tool_called = "None"
    
    # Check if we should use MCP or direct fallback calling
    # In stdio MCP mode, we launch the mcp_server/main.py as a subprocess
    mcp_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "mcp_server", "main.py"))
    
    # Establish MCP connection parameters
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[mcp_path],
        env=os.environ.copy()
    )
    
    try:
        # 1. Attempt to connect via standard MCP stdio channel
        trace_logs.append(f"Initiating MCP Client: Connecting to {mcp_path}")
        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                # Initialize session
                await session.initialize()
                trace_logs.append("MCP Connection established successfully.")
                
                # Check intent & execute tool via MCP Server
                if "tiết kiệm" in prompt_lower and ("đến hạn" in prompt_lower or "đáo hạn" in prompt_lower):
                    tool_called = "get_savings_due_this_week"
                    trace_logs.append(f"Executing MCP Tool: {tool_called}")
                    result = await session.call_tool(tool_called, {})
                    crm_context = result.content[0].text
                    trace_logs.append(f"MCP Tool returned {len(crm_context)} characters of data.")
                    
                elif matched_customer_id:
                    tool_called = "get_customer_profile"
                    arguments = {"customer_id": matched_customer_id}
                    trace_logs.append(f"Executing MCP Tool: {tool_called} with args {arguments} (Matched: {matched_customer_name})")
                    result = await session.call_tool(tool_called, arguments)
                    crm_context = result.content[0].text
                    trace_logs.append(f"MCP Tool returned customer {matched_customer_name} ({matched_customer_id}) profile data.")
                    
                elif "chiến dịch" in prompt_lower or "campaign" in prompt_lower:
                    tool_called = "get_active_campaigns"
                    trace_logs.append(f"Executing MCP Tool: {tool_called}")
                    result = await session.call_tool(tool_called, {})
                    crm_context = result.content[0].text
                    trace_logs.append("MCP Tool returned active campaigns.")
                    
                elif "lưu crm" in prompt_lower:
                    # Save a mock interaction and email draft for KH001 as demo
                    tool_called = "save_email_draft"
                    arguments = {
                        "customer_id": "KH001",
                        "subject": "[Bank A] Nhắc nhở đáo hạn tiết kiệm - Lê Văn Khang",
                        "body": "Nội dung email nhắc nhở tất toán...",
                        "rm_name": rm_name
                    }
                    trace_logs.append(f"Executing MCP Tool: {tool_called}")
                    result = await session.call_tool(tool_called, arguments)
                    crm_context = result.content[0].text
                    trace_logs.append("MCP Tool save_email_draft complete.")
                elif "sản phẩm" in prompt_lower or "gói" in prompt_lower or "lãi suất" in prompt_lower or "bảo hiểm" in prompt_lower:
                    tool_called = "query_product_knowledge"
                    trace_logs.append(f"Executing MCP Tool: {tool_called}")
                    result = await session.call_tool(tool_called, {})
                    crm_context = result.content[0].text
                    trace_logs.append("MCP Tool returned product knowledge data.")
                    
                elif "mẫu" in prompt_lower or "template" in prompt_lower:
                    tool_called = "get_email_template"
                    trace_logs.append(f"Executing MCP Tool: {tool_called}")
                    result = await session.call_tool(tool_called, {})
                    crm_context = result.content[0].text
                    trace_logs.append("MCP Tool returned care templates.")
                    
                else:
                    tool_called = "get_base_context"
                    trace_logs.append("No specific intent matched. Compiling default base context...")
                    try:
                        async with httpx.AsyncClient() as client:
                            db_resp = await client.get("http://127.0.0.1:8001/api/database")
                            db_data = db_resp.json()
                        
                        if isinstance(db_data, dict) and not ("customers" in db_data or "products" in db_data):
                            crm_context = json.dumps(db_data, ensure_ascii=False, indent=2)
                        elif isinstance(db_data, list):
                            crm_context = json.dumps(db_data, ensure_ascii=False, indent=2)
                        else:
                            prod_res = await session.call_tool("query_product_knowledge", {})
                            crm_context = (
                                f"=== DANH SÁCH TẤT CẢ KHÁCH HÀNG TRONG HỆ THỐNG ===\n{json.dumps(customers, ensure_ascii=False, indent=2)}\n\n"
                                f"=== DANH MỤC SẢN PHẨM / DỊCH VỤ ===\n{prod_res.content[0].text}"
                            )
                        trace_logs.append("Compiled base context successfully.")
                    except Exception as ex:
                        trace_logs.append(f"Error compiling base context: {ex}")
                    
    except Exception as e:
        # 2. Fallback: If MCP subprocess fails, directly call mock CRM APIs via HTTP client
        trace_logs.append(f"MCP Server connection failed: {str(e)}. Triggering API Fallback...")
        
        async with httpx.AsyncClient() as client:
            try:
                if "tiết kiệm" in prompt_lower and ("đến hạn" in prompt_lower or "đáo hạn" in prompt_lower):
                    tool_called = "API_Direct_get_savings_due"
                    trace_logs.append("GET http://127.0.0.1:8001/api/customers?due_within_days=7")
                    resp = await client.get("http://127.0.0.1:8001/api/customers?due_within_days=7")
                    crm_context = resp.text
                elif matched_customer_id:
                    tool_called = "API_Direct_get_customer_profile"
                    trace_logs.append(f"GET http://127.0.0.1:8001/api/customers/{matched_customer_id}")
                    profile_resp = await client.get(f"http://127.0.0.1:8001/api/customers/{matched_customer_id}")
                    opps_resp = await client.get(f"http://127.0.0.1:8001/api/customers/{matched_customer_id}/opportunities")
                    ints_resp = await client.get(f"http://127.0.0.1:8001/api/customers/{matched_customer_id}/interactions")
                    
                    profile = profile_resp.json()
                    profile["opportunities"] = opps_resp.json() if opps_resp.status_code == 200 else []
                    profile["interactions"] = ints_resp.json() if ints_resp.status_code == 200 else []
                    crm_context = json.dumps(profile, ensure_ascii=False)
                elif "chiến dịch" in prompt_lower or "campaign" in prompt_lower:
                    tool_called = "API_Direct_get_campaigns"
                    trace_logs.append("GET http://127.0.0.1:8001/api/campaigns")
                    resp = await client.get("http://127.0.0.1:8001/api/campaigns")
                    crm_context = resp.text
                elif "lưu crm" in prompt_lower:
                    tool_called = "API_Direct_save_draft"
                    trace_logs.append("POST http://127.0.0.1:8001/api/draft-email")
                    payload = {
                        "customer_id": "KH001",
                        "subject": "[Bank A] Nhắc nhở đáo hạn tiết kiệm - Lê Văn Khang",
                        "body": "Nội dung email nhắc nhở tất toán...",
                        "rm_name": rm_name
                    }
                    resp = await client.post("http://127.0.0.1:8001/api/draft-email", json=payload)
                    crm_context = resp.text
                elif "sản phẩm" in prompt_lower or "gói" in prompt_lower or "lãi suất" in prompt_lower or "bảo hiểm" in prompt_lower:
                    tool_called = "API_Direct_get_products"
                    trace_logs.append("GET http://127.0.0.1:8001/api/products")
                    resp = await client.get("http://127.0.0.1:8001/api/products")
                    crm_context = resp.text
                elif "mẫu" in prompt_lower or "template" in prompt_lower:
                    tool_called = "API_Direct_get_templates"
                    trace_logs.append("GET http://127.0.0.1:8001/api/templates")
                    resp = await client.get("http://127.0.0.1:8001/api/templates")
                    crm_context = resp.text
                else:
                    tool_called = "API_Direct_get_base_context"
                    trace_logs.append("GET default profile and products from API...")
                    try:
                        db_resp = await client.get("http://127.0.0.1:8001/api/database")
                        db_data = db_resp.json()
                        if isinstance(db_data, dict) and not ("customers" in db_data or "products" in db_data):
                            crm_context = json.dumps(db_data, ensure_ascii=False, indent=2)
                        elif isinstance(db_data, list):
                            crm_context = json.dumps(db_data, ensure_ascii=False, indent=2)
                        else:
                            prod_resp = await client.get("http://127.0.0.1:8001/api/products")
                            crm_context = (
                                f"=== DANH SÁCH TẤT CẢ KHÁCH HÀNG TRONG HỆ THỐNG ===\n{json.dumps(customers, ensure_ascii=False, indent=2)}\n\n"
                                f"=== DANH MỤC SẢN PHẨM / DỊCH VỤ ===\n{prod_resp.text}"
                            )
                    except Exception as api_ex:
                        trace_logs.append(f"API Fallback also failed: {api_ex}")
            except Exception as api_err:
                trace_logs.append(f"API Fallback also failed: {str(api_err)}")
                crm_context = ""
                
    # 3. Call LLM (Gemini or local generator) with CRM context data
    ai_response = await generate_response(user_msg, crm_context)
    
    # 4. Write Audit Log
    log_audit(
        rm_name=rm_name,
        action="Chat Query",
        details=f"Prompt: '{user_msg}' | Tool Called: {tool_called} | Context Size: {len(crm_context)} chars"
    )
    
    action_required = "email" if ("soạn" in prompt_lower or "email" in prompt_lower or "thư" in prompt_lower) else ("call" if ("gọi" in prompt_lower or "script" in prompt_lower or "kịch bản" in prompt_lower) else None)
    return {
        "response": ai_response,
        "trace_logs": trace_logs,
        "tool_called": tool_called,
        "matched_customer_id": matched_customer_id or "KH001",
        "action_required": action_required
    }

@app.post("/api/upload-database")
async def upload_database_proxy(append: bool = False, file: UploadFile = File(...)):
    async with httpx.AsyncClient() as client:
        try:
            files = {"file": (file.filename, await file.read(), file.content_type)}
            response = await client.post("http://127.0.0.1:8001/api/upload-database", params={"append": append}, files=files)
            return response.json()
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Lỗi proxy upload cơ sở dữ liệu: {str(e)}")

@app.delete("/api/upload-database")
async def delete_database_proxy():
    async with httpx.AsyncClient() as client:
        try:
            response = await client.delete("http://127.0.0.1:8001/api/database")
            return response.json()
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Lỗi proxy xóa cơ sở dữ liệu: {str(e)}")

@app.get("/api/crm/{path:path}")
async def crm_proxy_get(path: str, request: Request):
    async with httpx.AsyncClient() as client:
        try:
            params = dict(request.query_params)
            response = await client.get(f"http://127.0.0.1:8001/api/{path}", params=params)
            return response.json()
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Lỗi CRM GET proxy: {str(e)}")

@app.post("/api/crm/{path:path}")
async def crm_proxy_post(path: str, request: Request):
    async with httpx.AsyncClient() as client:
        try:
            body = await request.json()
            response = await client.post(f"http://127.0.0.1:8001/api/{path}", json=body)
            return response.json()
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Lỗi CRM POST proxy: {str(e)}")

# Mount frontend folder for serving static client files
frontend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "frontend"))
if os.path.exists(frontend_dir):
    app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    # Start agent orchestrator on port 8000
    uvicorn.run(app, host="127.0.0.1", port=8000)
