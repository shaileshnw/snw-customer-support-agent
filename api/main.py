"""FastAPI backend with Supabase Postgres and Razorpay billing."""
import os
import psycopg2
from psycopg2.extras import RealDictCursor
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from dotenv import load_dotenv
from typing import List, Dict
from api.agent_core import run_agent
from api.billing import increment_usage

load_dotenv()

app = FastAPI(title='Support Agent API', version='1.0.0')

DATABASE_URL = os.getenv('DATABASE_URL')

def get_db():
    """Return a new database connection."""
    return psycopg2.connect(DATABASE_URL, sslmode='require')

def init_db():
    """Tables are created via Supabase SQL Editor, but this ensures idempotency."""
    conn = get_db()
    cur = conn.cursor()
    cur.execute('''
        CREATE TABLE IF NOT EXISTS usage (
            id SERIAL PRIMARY KEY,
            customer_id TEXT NOT NULL,
            timestamp TIMESTAMPTZ DEFAULT NOW(),
            message TEXT NOT NULL
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS subscriptions (
            customer_id TEXT PRIMARY KEY,
            subscription_id TEXT NOT NULL,
            quantity INTEGER DEFAULT 0
        )
    ''')
    conn.commit()
    cur.close()
    conn.close()

init_db()

class ChatRequest(BaseModel):
    messages: List[Dict[str, str]]  # [{"role": "user", "content": "..."}, ...]
    customer_id: str = 'demo_customer'

class ChatResponse(BaseModel):
    reply: str
    customer_id: str
    billing_reported: bool

@app.post('/chat', response_model=ChatResponse)
async def chat(request: ChatRequest):
    # The last message is the current user input
    user_message = request.messages[-1]["content"]

    # Pass the FULL history to the agent
    # (You will need to update run_agent to accept a list of messages)
    try:
        reply = run_agent(request.messages)  # <-- change run_agent signature
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    # ... rest of your billing/logging code stays the same ...

    conn = get_db()
    cur = conn.cursor()

    # Log usage
    cur.execute(
        'INSERT INTO usage (customer_id, message) VALUES (%s, %s)',
        (request.customer_id, request.message)
    )
    conn.commit()

    # Increment Razorpay subscription quantity
    billing_ok = False
    cur.execute(
        'SELECT subscription_id, quantity FROM subscriptions WHERE customer_id = %s',
        (request.customer_id,)
    )
    row = cur.fetchone()
    if row:
        sub_id, current_qty = row
        result = increment_usage(sub_id, current_qty)
        if result['success']:
            cur.execute(
                'UPDATE subscriptions SET quantity = %s WHERE customer_id = %s',
                (current_qty + 1, request.customer_id)
            )
            conn.commit()
            billing_ok = True
        else:
            print('⚠️ Razorpay update failed:', result['error'])
    else:
        print('⚠️ No subscription for', request.customer_id, '- billing skipped')

    cur.close()
    conn.close()
    return ChatResponse(reply=reply, customer_id=request.customer_id, billing_reported=billing_ok)

@app.post('/subscribe/{customer_id}')
async def subscribe(customer_id: str):
    from api.billing import create_subscription
    result = create_subscription(customer_id)
    if not result['success']:
        raise HTTPException(status_code=500, detail=result['error'])
    sub = result['subscription']

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        'INSERT INTO subscriptions (customer_id, subscription_id, quantity) VALUES (%s, %s, 0) '
        'ON CONFLICT (customer_id) DO UPDATE SET subscription_id = EXCLUDED.subscription_id, quantity = 0',
        (customer_id, sub['id'])
    )
    conn.commit()
    cur.close()
    conn.close()
    return {'subscription_id': sub['id'], 'authorization_url': sub['short_url']}

@app.get('/health')
async def health():
    try:
        conn = get_db()
        conn.close()
        return {'status': 'ok', 'database': 'connected'}
    except Exception as e:
        return {'status': 'error', 'database': str(e)}

@app.get('/usage/{customer_id}')
async def get_usage(customer_id: str):
    conn = get_db()
    cur = conn.cursor()
    cur.execute('SELECT COUNT(*) FROM usage WHERE customer_id = %s', (customer_id,))
    count = cur.fetchone()[0]
    cur.close()
    conn.close()
    return {'customer_id': customer_id, 'total_messages': count}

@app.get("/")
async def root():
    return {"status": "ok", "service": "support-agent", "docs": "/docs"}