/**
 * Signing in and creating a production.
 *
 * These two forms are the only way into the app, so what they must get right
 * is narrow and matters: send exactly what was typed, land on the right page,
 * say what the server said when it refuses, and never accept a second click
 * while the first is still in flight.
 */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import LoginPage from "./LoginPage.jsx";
import RegisterPage from "./RegisterPage.jsx";

const auth = vi.hoisted(() => ({ value: {} }));

vi.mock("../../shared/AuthContext.jsx", () => ({ useAuth: () => auth.value }));
// The shell is a logo and a theme toggle; neither is what is under test.
vi.mock("./AuthLayout.jsx", () => ({
  default: ({ title, children, footer }) => (
    <div>
      <h1>{title}</h1>
      {children}
      <p>{footer}</p>
    </div>
  ),
}));

function show(page, entry) {
  render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/register" element={<RegisterPage />} />
        <Route path="/overview" element={<p>the overview</p>} />
        <Route path="/new" element={<p>the new script page</p>} />
        <Route path="/cast" element={<p>the cast page</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

// By the start of the label: the sign-up password's label carries its hint too.
const field = (label) => screen.getByLabelText(new RegExp(`^${label}`));
const type = (label, value) => fireEvent.change(field(label), { target: { value } });

async function press(name) {
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name }));
  });
}

/** A promise the test settles by hand, to look at the page mid-request. */
function pending() {
  let settle;
  const promise = new Promise((resolve, reject) => {
    settle = { resolve, reject };
  });
  return { promise, ...settle };
}

beforeEach(() => {
  auth.value = { user: null, ready: true, login: vi.fn(), register: vi.fn() };
});

describe("signing in", () => {
  it("sends the email and password and opens the overview", async () => {
    auth.value.login.mockResolvedValue({});
    show(<LoginPage />, "/login");

    type("Email", "producer@example.com");
    type("Password", "correct horse 42");
    await press(/sign in/i);

    expect(auth.value.login).toHaveBeenCalledWith("producer@example.com", "correct horse 42");
    expect(screen.getByText("the overview")).toBeInTheDocument();
  });

  it("returns to the page that sent the visitor to sign in", async () => {
    auth.value.login.mockResolvedValue({});
    show(<LoginPage />, { pathname: "/login", state: { from: "/cast" } });

    type("Email", "producer@example.com");
    type("Password", "correct horse 42");
    await press(/sign in/i);

    expect(screen.getByText("the cast page")).toBeInTheDocument();
  });

  it("shows the server's reason and stays on the form when refused", async () => {
    auth.value.login.mockRejectedValue(new Error("Incorrect email or password."));
    show(<LoginPage />, "/login");

    type("Email", "producer@example.com");
    type("Password", "wrong");
    await press(/sign in/i);

    expect(screen.getByRole("alert")).toHaveTextContent("Incorrect email or password.");
    expect(screen.getByRole("button", { name: /sign in/i })).toBeEnabled();
    expect(screen.queryByText("the overview")).not.toBeInTheDocument();
  });

  it("clears an old refusal as soon as the next attempt starts", async () => {
    auth.value.login.mockRejectedValueOnce(new Error("Too many attempts."));
    show(<LoginPage />, "/login");
    type("Email", "producer@example.com");
    type("Password", "wrong");
    await press(/sign in/i);
    expect(screen.getByRole("alert")).toBeInTheDocument();

    const second = pending();
    auth.value.login.mockReturnValue(second.promise);
    await press(/sign in/i);

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await act(async () => second.resolve({}));
  });

  it("cannot be submitted twice while the first request is in flight", async () => {
    const request = pending();
    auth.value.login.mockReturnValue(request.promise);
    show(<LoginPage />, "/login");
    type("Email", "producer@example.com");
    type("Password", "correct horse 42");
    await press(/sign in/i);

    const button = screen.getByRole("button", { name: /signing in/i });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(auth.value.login).toHaveBeenCalledTimes(1);

    await act(async () => request.resolve({}));
  });

  it("sends someone already signed in straight past the form", () => {
    auth.value.user = { name: "Ana" };
    show(<LoginPage />, "/login");

    expect(screen.getByText("the overview")).toBeInTheDocument();
    expect(screen.queryByLabelText(/^Password/)).not.toBeInTheDocument();
  });

  it("waits for the stored session to be checked before deciding", () => {
    // `user` is null until the session check finishes; redirecting on that
    // alone would be wrong, and so would redirecting before `ready`.
    auth.value = { ...auth.value, user: { name: "Ana" }, ready: false };
    show(<LoginPage />, "/login");

    expect(field("Password")).toBeInTheDocument();
  });
});

describe("creating a production", () => {
  function fill(password = "long enough 42") {
    type("Production name", "Neon Nights");
    type("Your name", "Ana Ruiz");
    type("Email", "ana@example.com");
    type("Password", password);
  }

  it("sends the whole form and opens the new script page", async () => {
    auth.value.register.mockResolvedValue({});
    show(<RegisterPage />, "/register");

    fill();
    await press(/create production/i);

    expect(auth.value.register).toHaveBeenCalledWith({
      production_name: "Neon Nights",
      name: "Ana Ruiz",
      email: "ana@example.com",
      password: "long enough 42",
    });
    expect(screen.getByText("the new script page")).toBeInTheDocument();
  });

  it("warns about a short password while it is being typed", () => {
    show(<RegisterPage />, "/register");
    const hint = screen.getByText(/at least 10 characters/i);
    expect(hint).toHaveClass("muted"); // nothing typed yet: a hint, not a warning

    type("Password", "short");
    expect(hint).toHaveClass("text-warn");

    type("Password", "long enough 42");
    expect(hint).toHaveClass("muted");
  });

  it("asks the browser to hold a password under ten characters", () => {
    show(<RegisterPage />, "/register");

    expect(field("Password")).toHaveAttribute("minlength", "10");
    expect(field("Password")).toBeRequired();
    expect(field("Email")).toHaveAttribute("type", "email");
  });

  it("shows the server's reason and keeps what was typed", async () => {
    auth.value.register.mockRejectedValue(new Error("That email already has an account."));
    show(<RegisterPage />, "/register");

    fill();
    await press(/create production/i);

    expect(screen.getByRole("alert")).toHaveTextContent("That email already has an account.");
    expect(field("Production name")).toHaveValue("Neon Nights");
    expect(field("Email")).toHaveValue("ana@example.com");
  });

  it("cannot be submitted twice while the first request is in flight", async () => {
    const request = pending();
    auth.value.register.mockReturnValue(request.promise);
    show(<RegisterPage />, "/register");
    fill();
    await press(/create production/i);

    const button = screen.getByRole("button", { name: /creating/i });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(auth.value.register).toHaveBeenCalledTimes(1);

    await act(async () => request.resolve({}));
  });
});
