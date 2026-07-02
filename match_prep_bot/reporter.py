"""Progress logging + final email report."""

import datetime
import smtplib
import ssl
from email.mime.text import MIMEText


class Reporter:
    def __init__(self, smtp_cfg, report_from, report_to):
        self.smtp_cfg = smtp_cfg or {}
        self.report_from = report_from
        self.report_to = report_to
        self.lines = []

    def log(self, msg):
        line = f"[{datetime.datetime.now():%H:%M:%S}] {msg}"
        print(line, flush=True)
        self.lines.append(line)

    def send_report(self, success, summary):
        status = "SUCCESS" if success else "STOPPED"
        subject = f"[Sharpness Bot] {status}: {summary[:70]}"
        body = f"{status}\n\n{summary}\n\n--- run log ---\n" + "\n".join(self.lines)
        self.log(f"FINISHED ({status}): {summary}")
        self._email(subject, body)

    def _email(self, subject, body):
        host = self.smtp_cfg.get("host")
        if not host:
            self.log("(email disabled: SMTP_HOST not set; report above is the full output)")
            return
        try:
            port = int(self.smtp_cfg.get("port", 465))
            user = self.smtp_cfg.get("user")
            password = self.smtp_cfg.get("password")
            msg = MIMEText(body)
            msg["Subject"] = subject
            msg["From"] = self.report_from or user
            msg["To"] = self.report_to
            ctx = ssl.create_default_context()
            with smtplib.SMTP_SSL(host, port, context=ctx) as s:
                if user:
                    s.login(user, password)
                s.sendmail(self.report_from or user, [self.report_to], msg.as_string())
            self.log(f"emailed report to {self.report_to}")
        except Exception as e:
            self.log(f"(email failed: {e})")
