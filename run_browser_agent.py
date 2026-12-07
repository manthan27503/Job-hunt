import asyncio
import os
import sys
from dotenv import load_dotenv
from browser_use import Agent, Browser
from browser_use.llm import ChatGoogle

# Load environment variables
load_dotenv()

# Verify API Key
api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
if not api_key:
    print(
        "GEMINI_API_KEY is not set. Put it in .env; this script never ships a key.",
        file=sys.stderr,
    )
    raise SystemExit(2)

os.environ["GEMINI_API_KEY"] = api_key
os.environ["GOOGLE_API_KEY"] = api_key

# -------------------------------------------------------------
# 👤 MANTHANRAJ PATIL - CANDIDATE PROFILE & DATA VAULT
# -------------------------------------------------------------
MANTHANRAJ_PROFILE = {
    "identity": {
        "full_name": "Manthanraj Patil",
        "first_name": "Manthanraj",
        "last_name": "Patil",
        "email": "patilmanthanraje@gmail.com",
        "phone": "+91-7038991421",
        "location": "Pune, Maharashtra, India",
        "linkedin": "https://linkedin.com/in/manthanraj-patil-a887a5255",
        "github": "https://github.com/manthan27503",
        "work_authorization": "Authorized to work in India (Open to relocation / remote)"
    },
    "education": {
        "institute": "Indian Institute of Technology (ISM), Dhanbad",
        "degree": "Bachelor of Technology in Environmental Engineering",
        "gpa": "7.23 / 10.00",
        "dates": "Oct 2022 - May 2026",
        "location": "Dhanbad, Jharkhand, India"
    },
    "current_job": {
        "company": "Predis.ai",
        "title": "Growth Marketing Associate (SEO & Analytics)",
        "dates": "June 2026 - Present",
        "location": "Pune, Maharashtra, India",
        "summary": (
            "Analyzed performance data and developed an SEO & content strategy that scaled across 30+ pages, "
            "improving average organic ranking by 25%. Designed and executed controlled A/B experiments on page "
            "content and recommendation logic. Enhanced automated recommendation systems with LLM-driven analysis "
            "and built reporting dashboards in Looker Studio and Google Sheets for KPI tracking."
        )
    },
    "skills": {
        "languages_and_databases": "SQL (PostgreSQL, MySQL), Python (Pandas, NumPy, Matplotlib, Seaborn)",
        "bi_and_analytics_tools": "Power BI (DAX), Tableau, Excel (Pivot Tables, Power Query), Looker Studio, Google Analytics 4",
        "analytics_methods": "A/B Testing, KPI Tracking, Funnel Analysis, Exploratory Data Analysis (EDA), Data Cleaning, ETL",
        "product_and_business": "SaaS Metrics (CAC, LTV, Churn, MRR/ARR), AARRR Funnel, North Star Metric, Conversion Rate Optimization (CRO)",
        "soft_skills": "Analytical Thinking, Problem Solving, Cross-functional Leadership, Adaptability"
    },
    "summary": (
        "B.Tech from IIT (ISM) Dhanbad with hands-on experience turning raw data into actionable business decisions. "
        "Growth Marketing Associate at Predis.ai with proven track record improving organic ranking by 25% via LLM-driven "
        "analysis and structured A/B testing. Proficient in SQL, Python, Power BI, Tableau, and Excel, with experience "
        "building analytical dashboards on 20,000+ records to surface actionable business insights."
    )
}

# -------------------------------------------------------------
# ✍️ COVER LETTER GENERATOR FUNCTION
# -------------------------------------------------------------
async def generate_cover_letter(job_title: str, company_name: str, job_description: str = "", custom_instructions: str = "", output_pdf_path: str = None) -> str:
    """Generates a high-impact, institutional-grade cover letter using Manthanraj's verified track record."""
    from pydantic_ai.models.google import GoogleModel
    from pydantic_ai.providers.google import GoogleProvider
    from datetime import datetime
    
    print(f"✍️ Generating high-impact cover letter for {job_title} at {company_name}...")
    today = datetime.now().strftime("%d %B %Y")
    
    prompt = f"""
    You are an elite executive career consultant drafting a compelling, high-impact cover letter for Manthanraj Patil.
    Model the tone, rigor, and depth on institutional letters (like JPMorganChase and Blinkit).

    🚨 USER CUSTOM INSTRUCTIONS (MANDATORY TO FOLLOW):
    {custom_instructions if custom_instructions else "None provided. Follow standard high-impact guidelines."}

    CANDIDATE FACT BASE:
    - Name: Manthanraj Patil (+91-7038991421 | patilmanthanraje@gmail.com | Pune, Maharashtra, India)
    - Links: linkedin.com/in/manthanraj-patil-a887a5255 | github.com/manthan27503
    - Education: B.Tech from IIT (ISM) Dhanbad (Oct 2022 – May 2026, GPA: 7.23/10.00).
    - Current Job: Growth Marketing Associate (SEO & Analytics) at Predis.ai (June 2026 – Present, Pune).
    - Measurable Outcomes:
      * A/B tested recommendation logic across 10 pages, scaled to 30+ pages, achieving a verified 25% average organic ranking improvement.
      * Built reporting layers across 17+ pages and Looker Studio / Google Sheets dashboards to guide content roadmap priorities.
      * Integrated LLM-driven analysis into recommendation workflows to boost output accuracy and cut manual teammate effort.
    - Technical Projects:
      * SQL (PostgreSQL): 20,000+ Spotify tracks analyzed using window functions, CTEs, GROUP BY, and complex subqueries.
      * Dashboards: Pizza Sales Power BI dashboard with revenue KPIs (Revenue, AOV, Orders), category segmentation, and interactive drill-downs.
      * Python (Pandas, NumPy): 7,000+ Netflix records cleaned and analyzed for content distribution patterns.
    - Leadership: PR Head for Srijan'25 (IIT ISM Dhanbad), leading a 30-member team managing dignitary relations and cross-functional communications.

    TARGET ROLE:
    Role: {job_title} | Company: {company_name}
    Job Description: {job_description or "Data Analytics / Business Intelligence / Growth engineering role"}

    STRUCTURE:
    1. Header with contact info, Date ({today}), Hiring Team at {company_name}, Re: Application for {job_title}.
    2. Opening Hook: Pinpoint what the role fundamentally asks for and why your background provides a tested starting point.
    3. Predis.ai & IIT Impact: A/B testing on 10 pages scaled to 30+ pages (25% ranking gain), dashboards, LLM automation.
    4. Technical Projects Alignment (Bullet points): Spotify 20,000+ tracks (SQL window functions/CTEs), Pizza Sales (Power BI/AOV), Netflix (Python/Pandas).
    5. Leadership: PR Head for Srijan'25 (30-member team alignment).
    6. Confident & mature closing displaying hunger to contribute.

    Output ONLY the complete, ready-to-use cover letter text.
    """
    
    model = GoogleModel("gemini-3.1-flash-lite", provider=GoogleProvider(api_key=api_key))
    response = await model.request([{"role": "user", "parts": [{"text": prompt}]}])
    cover_letter = response.parts[0].text
    return cover_letter


# -------------------------------------------------------------
# 🚀 MAIN AGENT EXECUTION
# -------------------------------------------------------------
async def main():
    print("🤖 Initializing Gemini 3.1 Flash-Lite (Lowest Token Cost & Fastest)...")
    llm = ChatGoogle(
        model="gemini-3.1-flash-lite",
        api_key=api_key
    )

    # Launch local visible browser (free, uses Playwright Chromium)
    browser = Browser("chromium", headless=False)

    # Example: If your task requires a cover letter, the agent can use Manthanraj's profile
    task = f"""
    1. Go to https://en.wikipedia.org
    2. Search for 'Data analysis'
    3. Click on the first article
    4. Confirm the page title
    
    When applying to jobs or filling candidate forms, ALWAYS use Manthanraj's profile:
    {MANTHANRAJ_PROFILE}
    """

    print("🚀 Starting Agent... A browser window will open on your screen!")
    agent = Agent(
        task=task,
        llm=llm,
        browser=browser
    )

    result = await agent.run()
    print("\n✅ Task Finished!")
    print(result)

if __name__ == "__main__":
    asyncio.run(main())
