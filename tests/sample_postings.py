"""Representative job postings for the resume tests, one per role family.

Written for testing in the style of real entry-level Indian postings. They
contain tools that are NOT in your resumes (Snowflake, JIRA, R, Statistics,
Mixpanel, Salesforce) so the tests can check that gaps are flagged and never
claimed.
"""

from core.models import Job

POSTINGS = {
    "business_analyst": dict(
        company="Acme Fintech", role="Business Analyst",
        description=(
            "We are looking for a Business Analyst to work with stakeholders across product and operations. "
            "Responsibilities: gather and document business requirements, write user stories and BRDs, "
            "analyse business processes and recommend process improvements, track KPIs and build reports and "
            "dashboards in Excel and Power BI, present insights to leadership. Requirements: 0-2 years of "
            "experience, bachelor's degree, strong SQL and Excel, excellent communication. JIRA and Agile "
            "experience is a plus."
        ),
    ),
    "data_analyst": dict(
        company="Beta Analytics", role="Data Analyst",
        description=(
            "Data Analyst (0-2 years). Write SQL queries on large datasets, clean raw data and ensure data "
            "quality, perform exploratory data analysis in Python (Pandas, NumPy), build Tableau and Power BI "
            "dashboards, and share trends and insights with business teams. Knowledge of statistics, R or "
            "Snowflake is nice to have."
        ),
    ),
    "product_analyst": dict(
        company="Gamma Apps", role="Product Analyst",
        description=(
            "As a Product Analyst you will own product metrics: funnels, retention and cohort analysis, and "
            "user behaviour. Design and analyse A/B tests and experiments, define KPIs and a North Star metric, "
            "and build dashboards in Looker Studio or Tableau. SQL is a must. Experience with Mixpanel or "
            "Amplitude preferred. 0-1 years of experience."
        ),
    ),
    "consulting_analyst": dict(
        company="Delta Advisory", role="Associate Consultant - Strategy",
        description=(
            "Join our management consulting team as an Associate Consultant. You will do market research and "
            "competitor analysis, structured problem solving for clients, build Excel models and PowerPoint "
            "presentations, and support stakeholder management on client-facing engagements. Freshers and up "
            "to 2 years of experience. Strong communication and analytical thinking."
        ),
    ),
    "bi_analyst": dict(
        company="Zeta Retail", role="BI Analyst",
        description=(
            "BI Analyst (0-2 years) to build and maintain Power BI dashboards and MIS reports for business teams. "
            "Write SQL to pull and clean data, define and track KPIs, analyse sales trends and segments, and "
            "automate recurring reporting in Excel (Pivot Tables, Power Query). DAX is required; Tableau is a plus. "
            "Experience with SSRS or Qlik is nice to have."
        ),
    ),
    "growth_analyst": dict(
        company="Epsilon D2C", role="Growth Analyst",
        description=(
            "Growth Analyst for our D2C brand. Track acquisition and conversion rate across campaigns, run "
            "A/B experiments on landing pages, analyse funnels, CAC and LTV, work with SEO and marketing teams, "
            "and report weekly KPIs using Google Analytics 4, SQL and Excel. Salesforce experience is a plus. "
            "0-2 years."
        ),
    ),
}


def job(kind: str, **kw) -> Job:
    base = dict(POSTINGS[kind], source="test", location="Pune, India",
                job_url=f"https://example.invalid/{kind}")
    base.update(kw)
    return Job(**base)
