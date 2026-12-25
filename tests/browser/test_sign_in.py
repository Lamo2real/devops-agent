"""The sign-in screens in a real browser, with a made-up Cognito in front of them."""

import json

import pytest
from playwright.sync_api import expect
from test_crew_room import button, fits

EMAIL, SECRET = "ann@example.com", "ABCDEFGHIJKLMNOP"
TOKENS = {"AuthenticationResult": {"AccessToken": "dev", "RefreshToken": "refresh-1"}}
WRONG_CODE = (400, {"__type": "CodeMismatchException", "message": "Invalid verification code provided"})


@pytest.fixture
def cognito(page, address):
    """Answers in this order; `asked` keeps what the page sent."""
    page.expected += ["400"]
    page.emulate_media(reduced_motion="reduce")
    asked, answers = [], []

    def answer(route):
        action = route.request.headers["x-amz-target"].split(".")[1]
        asked.append((action, json.loads(route.request.post_data)))
        wanted, status, body = answers.pop(0)
        assert wanted == action
        route.fulfill(status=status, json=body, headers={"access-control-allow-origin": "*"})

    def config(route):
        route.fulfill(json={"region": "eu-north-1", "clientId": "client-1", "project": "acme-ops-prod"})

    page.route("**/api/config", config)
    page.route("https://cognito-idp.*.amazonaws.com/", answer)
    expect(page.get_by_role("navigation", name="Screens")).to_be_visible()  # signed in by itself, which must not happen after the next line
    page.evaluate("sessionStorage.clear()")
    page.goto(address)
    page.asked, page.answers = asked, answers
    return lambda *more: answers.extend((name, *(body if isinstance(body, tuple) else (200, body))) for name, body in more)


def sign_in(page, password="Temporary-pass-1", email=EMAIL):
    page.get_by_label("Email").fill(email)
    page.get_by_label("Password", exact=True).fill(password)
    button(page, "Sign in").click()


def signed_in(page):
    expect(page.get_by_role("navigation", name="Screens")).to_be_visible()
    assert page.answers == []


def test_the_first_sign_in(page, cognito):
    cognito(("InitiateAuth", {"ChallengeName": "NEW_PASSWORD_REQUIRED", "Session": "s1"}),
            ("RespondToAuthChallenge", {"ChallengeName": "MFA_SETUP", "Session": "s2"}),
            ("AssociateSoftwareToken", {"SecretCode": SECRET, "Session": "s3"}),
            ("VerifySoftwareToken", {"Status": "SUCCESS", "Session": "s4"}),
            ("RespondToAuthChallenge", TOKENS))
    button(page, "Get started").click()
    sign_in(page)
    page.get_by_label("New password").fill("My-own-password-1")
    button(page, "Save password").click()
    expect(page.get_by_role("img", name="Picture to scan with your authenticator app")).to_be_visible()
    assert fits(page)
    page.get_by_label("Now enter the 6-digit code your app shows").fill("123456")
    button(page, "Finish setting up").click()
    signed_in(page)
    assert [name for name, _ in page.asked] == ["InitiateAuth", "RespondToAuthChallenge", "AssociateSoftwareToken", "VerifySoftwareToken", "RespondToAuthChallenge"]
    assert page.asked[3][1]["UserCode"] == "123456" and page.asked[4][1]["Session"] == "s4"


def test_a_later_sign_in_takes_a_code_with_a_space(page, cognito):
    cognito(("InitiateAuth", {"ChallengeName": "SOFTWARE_TOKEN_MFA", "Session": "s1"}), ("RespondToAuthChallenge", TOKENS))
    button(page, "Get started").click()
    sign_in(page, "My-own-password-1")
    code = page.get_by_label("Enter the 6-digit code from your app")
    code.press_sequentially("123 456")  # typed, because fill() goes past the limit of the box
    page.mouse.move(0, 0)  # the edge of Continue lies under the pointer, and the button lifts there
    button(page, "Continue").click()
    signed_in(page)
    assert page.asked[1][1]["ChallengeResponses"]["SOFTWARE_TOKEN_MFA_CODE"] == "123456"


def test_a_new_password_after_a_wrong_code(page, cognito):
    cognito(("ForgotPassword", {}), ("ConfirmForgotPassword", WRONG_CODE), ("ConfirmForgotPassword", {}),
            ("InitiateAuth", {"ChallengeName": "SOFTWARE_TOKEN_MFA", "Session": "s1"}), ("RespondToAuthChallenge", TOKENS))
    button(page, "Get started").click()
    page.get_by_label("Email").fill(EMAIL)
    button(page, "Forgot your password?").click()
    expect(page.get_by_label("Email")).to_have_value(EMAIL)
    button(page, "Send me a code").click()
    page.get_by_label("Code from the email").fill("111111")
    page.get_by_label("New password").fill("My-new-password-1")
    button(page, "Save new password").click()
    expect(page.get_by_role("alert")).to_contain_text("Use the newest code we emailed")
    page.get_by_label("Code from the email").fill("222 222")
    page.get_by_label("New password").fill("My-new-password-1")
    button(page, "Save new password").click()
    page.get_by_label("Enter the 6-digit code from your app").fill("123456")
    button(page, "Continue").click()
    signed_in(page)
    assert [body["ConfirmationCode"] for name, body in page.asked if name == "ConfirmForgotPassword"] == ["111111", "222222"]


SCAN = [("InitiateAuth", {"ChallengeName": "MFA_SETUP", "Session": "s1"}), ("AssociateSoftwareToken", {"SecretCode": SECRET, "Session": "s2"})]
AGAIN = [SCAN[0], ("AssociateSoftwareToken", {"SecretCode": SECRET[::-1], "Session": "s4"})]
EXPIRED = (400, {"__type": "NotAuthorizedException", "message": "Invalid session for the user, session is expired."})


@pytest.mark.parametrize("email, warned", [(EMAIL, 1), ("bo@example.com", 0)])
def test_only_the_same_person_is_told_to_delete_the_older_picture(page, cognito, email, warned):
    cognito(*SCAN, ("VerifySoftwareToken", EXPIRED), *AGAIN)
    button(page, "Get started").click()
    sign_in(page)
    page.get_by_label("Now enter the 6-digit code").fill("123456")
    button(page, "Finish setting up").click()
    expect(page.get_by_role("alert")).to_contain_text("Your sign-in timed out")
    sign_in(page, email=email)
    expect(page.get_by_role("img", name="Picture to scan")).to_be_visible()
    expect(page.get_by_text("This is a new picture.", exact=False)).to_have_count(warned)


def test_a_finished_setup_leaves_nothing_for_the_next_person(page, cognito):
    cognito(*SCAN, ("VerifySoftwareToken", {"Status": "SUCCESS", "Session": "s3"}), ("RespondToAuthChallenge", TOKENS), ("RevokeToken", {}), *AGAIN)
    button(page, "Get started").click()
    sign_in(page)
    page.get_by_label("Now enter the 6-digit code").fill("123456")
    button(page, "Finish setting up").click()
    button(page, "Sign out").click()
    button(page, "Get started").click()
    sign_in(page)
    expect(page.get_by_role("img", name="Picture to scan")).to_be_visible()
    expect(page.get_by_text("This is a new picture.", exact=False)).to_have_count(0)


def test_a_server_that_answers_with_an_error_is_not_a_sign_in_problem(page, address):
    page.expected += ["500"]
    page.route("**/api/config", lambda route: route.fulfill(status=500, json={"error": "something broke"}))
    page.goto(address)
    expect(page.get_by_role("heading", name="We can't reach your Crew Room")).to_be_visible()
    page.unroute("**/api/config")
    button(page, "Try again").click()
    expect(page.get_by_role("navigation", name="Screens")).to_be_visible()
