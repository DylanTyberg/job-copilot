import importlib.util
from email.message import EmailMessage
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "sanitize_email.py"
spec = importlib.util.spec_from_file_location("sanitize_email", SCRIPT)
sanitize_email = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sanitize_email)


def eml() -> bytes:
    m = EmailMessage()
    m["From"] = "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>"
    m["To"] = "Pat Example <pat@example.com>"
    m["Delivered-To"] = "pat@example.com"
    m["Subject"] = "Pat, new jobs for software engineer in New York"
    m["Date"] = "Fri, 18 Dec 2026 08:00:00 -0500"
    m.set_content("Hi Pat, 3 new jobs. Software Engineer at Acme, New York, NY\nhttps://www.linkedin.com/comm/jobs/view/3912345678/?trackingId=AbC123xyz987&midToken=SECRETSECRET&refId=q")
    m.add_alternative(
        '<a href="https://www.linkedin.com/comm/jobs/view/3912345678/?trackingId=AbC123xyz987&amp;otpToken=SECRET">Software Engineer</a>'
        '<a href="https://click.example.com/redirect/Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MDEyMw12345">x</a> pat@example.com',
        subtype="html",
    )
    return bytes(m)


def test_secrets_and_identity_are_removed_but_the_structure_stays():
    out = sanitize_email.sanitize_message(eml(), ["Pat"])
    assert "From: jobalerts-noreply@linkedin.com" in out
    assert "Subject: <scrubbed>, new jobs for software engineer in New York" in out
    for secret in ("SECRETSECRET", "SECRET", "AbC123xyz987", "pat@example.com", "Pat Example", "Delivered-To", "Zm9vYmFy"):
        assert secret not in out, secret
    assert "Software Engineer at Acme, New York, NY" in out                       # job content is kept
    assert "https://www.linkedin.com/comm/jobs/view/3912345678/?trackingId=<12 chars>&midToken=<12 chars>&refId=<1 chars>" in out
    assert "&amp;otpToken=<6 chars>" in out                                          # html entities stay html
    assert "redirect/<token>" in out


def test_a_jobright_posting_id_is_kept_but_its_tracking_values_are_not():
    out = sanitize_email.clean_url("https://jobright.ai/jobs/info/66f0aa11bb22cc33dd44ee55?utm_source=ABCD&amp;imp_id=Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MDEyMw")
    assert out.startswith("https://jobright.ai/jobs/info/66f0aa11bb22cc33dd44ee55?utm_source=<4 chars>")
    assert "Zm9vYmFy" not in out
    # other hosts keep the old behaviour
    assert sanitize_email.clean_url("https://click.example.com/jobs/info/66f0aa11bb22cc33dd44ee55") == "https://click.example.com/jobs/info/<token>"
