"""Load demo data so you can try Qrafted straight away.

    python3 seed_demo.py                  # the institute "demo" (created with a one-year licence if missing)
    python3 seed_demo.py --institute abc  # another institute

Creates batches A and B, Physics / Chemistry / Mathematics with JEE chapter lists, three demo
teachers (password: demo-pass-1) and a few hundred generated practice questions for the
Physics and Mathematics workspaces of Batch A. Safe to run twice: it adds nothing that exists.
The questions are generated from formulas so the answers are correct, but they are demo content:
replace them with your own bank.
"""
import argparse
import os
import random
from datetime import timedelta

import control
import db
import engine
import syllabus
import tenancy

rng = random.Random(2026)

CHAPTERS = {
    "Physics": ["Kinematics", "Laws of Motion", "Work, Energy and Power", "Current Electricity", "Ray Optics",
                "Rotational Motion", "Gravitation", "Thermodynamics", "Electrostatics", "Magnetism",
                "Waves and Sound", "Modern Physics"],
    "Chemistry": ["Mole Concept", "Atomic Structure", "Chemical Bonding", "Thermodynamics (Chemistry)",
                  "Chemical Equilibrium", "Electrochemistry", "Chemical Kinetics", "Organic: GOC",
                  "Hydrocarbons", "Coordination Compounds", "p-Block Elements", "Biomolecules"],
    "Mathematics": ["Quadratic Equations", "Sequences and Series", "Differentiation", "Integration",
                    "Limits and Continuity", "Probability", "Vectors and 3D", "Matrices and Determinants",
                    "Conic Sections", "Straight Lines", "Complex Numbers", "Permutations and Combinations"],
}

# Each demo chapter is one master syllabus topic (syllabus/*.txt).
MASTER = {
    "Kinematics": "physics.kinematics.motion-in-a-straight-line",
    "Laws of Motion": "physics.laws-of-motion.newton-s-laws-and-momentum",
    "Work, Energy and Power": "physics.work-energy-and-power.work-energy-and-power",
    "Current Electricity": "physics.current-electricity.ohm-s-law-and-resistance",
    "Ray Optics": "physics.optics.refraction-and-lenses",
    "Rotational Motion": "physics.rotational-motion.moment-of-inertia",
    "Gravitation": "physics.gravitation.gravitation",
    "Thermodynamics": "physics.thermodynamics.laws-of-thermodynamics",
    "Electrostatics": "physics.electrostatics.electric-field-and-dipole",
    "Magnetism": "physics.magnetic-effects-of-current-and-magnetism.magnetism-and-magnetic-materials",
    "Waves and Sound": "physics.oscillations-and-waves.wave-motion",
    "Modern Physics": "physics.dual-nature-of-matter-and-radiation.photoelectric-effect",
    "Mole Concept": "chemistry.some-basic-concepts-in-chemistry.mole-concept-and-stoichiometry",
    "Atomic Structure": "chemistry.atomic-structure.bohr-model-and-hydrogen-spectrum",
    "Chemical Bonding": "chemistry.chemical-bonding-and-molecular-structure.vsepr-hybridisation-and-resonance",
    "Thermodynamics (Chemistry)": "chemistry.chemical-thermodynamics.first-law-and-thermochemistry",
    "Chemical Equilibrium": "chemistry.equilibrium.chemical-equilibrium",
    "Electrochemistry": "chemistry.redox-reactions-and-electrochemistry.electrochemistry",
    "Chemical Kinetics": "chemistry.chemical-kinetics.chemical-kinetics",
    "Organic: GOC": "chemistry.basic-principles-of-organic-chemistry.reaction-intermediates-and-electronic-effects",
    "Hydrocarbons": "chemistry.hydrocarbons.alkenes-and-alkynes",
    "Coordination Compounds": "chemistry.coordination-compounds.coordination-compounds",
    "p-Block Elements": "chemistry.p-block-elements.general-trends-in-p-block",
    "Biomolecules": "chemistry.biomolecules.biomolecules",
    "Quadratic Equations": "mathematics.quadratic-equations.quadratic-equations",
    "Sequences and Series": "mathematics.sequences-and-series.sequences-and-series",
    "Differentiation": "mathematics.limits-continuity-and-differentiability.differentiation",
    "Integration": "mathematics.integral-calculus.indefinite-integrals",
    "Limits and Continuity": "mathematics.limits-continuity-and-differentiability.limits",
    "Probability": "mathematics.probability.probability",
    "Vectors and 3D": "mathematics.vector-algebra.vectors",
    "Matrices and Determinants": "mathematics.matrices-and-determinants.determinants-and-linear-equations",
    "Conic Sections": "mathematics.coordinate-geometry.conic-sections",
    "Straight Lines": "mathematics.coordinate-geometry.straight-lines",
    "Complex Numbers": "mathematics.complex-numbers.complex-numbers",
    "Permutations and Combinations": "mathematics.permutations-and-combinations.permutations-and-combinations",
}


def num(x):
    return str(int(x)) if float(x).is_integer() else ("%g" % round(x, 4))


def mcq(text, correct, wrongs, difficulty, solution="", unit=""):
    ws = []
    for w in wrongs:
        if w != correct and w not in ws:
            ws.append(w)
    step = 1
    while len(ws) < 3:
        for cand in (correct + step, correct - step):
            if cand != correct and cand not in ws and len(ws) < 3:
                ws.append(cand)
        step += 1
    choices = [correct] + ws[:3]
    rng.shuffle(choices)
    return {"qtype": "mcq_single", "difficulty": difficulty, "text": text, "solution": solution,
            "opt_a": num(choices[0]) + unit, "opt_b": num(choices[1]) + unit, "opt_c": num(choices[2]) + unit,
            "opt_d": num(choices[3]) + unit, "answer": "ABCD"[choices.index(correct)]}


def numeric(text, answer, difficulty, solution=""):
    return {"qtype": "numerical", "difficulty": difficulty, "text": text, "answer": num(answer), "solution": solution}


# ---- Physics ----------------------------------------------------------------------------------

def k_mcq1():
    u, a, t = rng.randint(0, 20), rng.randint(1, 6), rng.randint(2, 10)
    v = u + a * t
    return mcq(f"A particle moving at ${u}$ m/s has a uniform acceleration of ${a}$ m/s$^2$ along its velocity. Its speed after ${t}$ s (in m/s) is",
               v, [u + a, a * t, v + a], 1, "$v = u + at$")


def k_mcq2():
    t = rng.randint(2, 7)
    return mcq(f"A stone dropped from a tower takes ${t}$ s to reach the ground. Taking $g = 10$ m/s$^2$, the height of the tower (in m) is",
               5 * t * t, [10 * t * t, 5 * t, 10 * t], 2, "$h = \\tfrac12 g t^2$")


def k_mcq3():
    v1, v2, avg = rng.choice([(20, 30, 24), (40, 60, 48), (30, 45, 36), (10, 15, 12), (60, 90, 72)])
    return mcq(f"A car covers the first half of a journey at ${v1}$ km/h and the second half at ${v2}$ km/h. Its average speed (in km/h) is",
               avg, [(v1 + v2) / 2, v1 + v2 - avg, avg + 4], 3, "Average speed over equal distances is the harmonic mean.")


def k_num1():
    u, a, t = rng.randint(2, 12), rng.choice([2, 4, 6, 8]), rng.randint(2, 8)
    return numeric(f"A body starts with speed ${u}$ m/s and accelerates uniformly at ${a}$ m/s$^2$. The distance covered in ${t}$ s (in m) is",
                   u * t + a * t * t // 2, 2, "$s = ut + \\tfrac12 a t^2$")


def k_num2():
    a = rng.choice([4, 5, 8, 10])
    return numeric(f"A car speeds up uniformly from $10$ m/s to $30$ m/s with an acceleration of ${a}$ m/s$^2$. The distance covered (in m) is",
                   (900 - 100) / (2 * a), 3, "$v^2 = u^2 + 2as$")


def l_mcq1():
    m, a = rng.randint(2, 10), rng.randint(2, 8)
    return mcq(f"A force acts on a ${m}$ kg block and gives it an acceleration of ${a}$ m/s$^2$. The force (in N) is", m * a, [m + a, m * a * 2, a], 1, "$F = ma$")


def l_mcq2():
    mu, m = rng.choice([0.2, 0.25, 0.4, 0.5]), rng.choice([2, 4, 5, 10, 20])
    return mcq(f"A ${m}$ kg block rests on a horizontal surface with $\\mu = {mu}$. Taking $g = 10$ m/s$^2$, the limiting friction (in N) is",
               mu * m * 10, [m * 10, mu * m, mu * 10], 2, "$f = \\mu m g$")


def l_mcq3():
    m1, m2, a = rng.choice([(3, 1, 5), (5, 3, 2.5), (7, 3, 4), (9, 1, 8), (6, 2, 5)])
    return mcq(f"Masses ${m1}$ kg and ${m2}$ kg hang over a light frictionless pulley (Atwood machine). Taking $g = 10$ m/s$^2$, the acceleration (in m/s$^2$) is",
               a, [a * 2, a / 2, 10 * m2 / m1], 3, "$a = \\frac{(m_1 - m_2) g}{m_1 + m_2}$")


def l_num1():
    m, a, t = rng.choice([2, 4, 5]), rng.randint(2, 6), rng.randint(2, 6)
    return numeric(f"A constant force of ${m * a}$ N acts for ${t}$ s on a ${m}$ kg body initially at rest. Its final speed (in m/s) is", a * t, 2, "$v = Ft/m$")


def l_num2():
    L = rng.choice([10, 40, 90, 160])
    return numeric(f"A block slides from rest down a smooth incline of $30^\\circ$ for a length of ${L}$ m. Taking $g = 10$ m/s$^2$, the time taken (in s) is",
                   (0.4 * L) ** 0.5, 3, "$a = g\\sin\\theta = 5$, $L = \\tfrac12 a t^2$")


def w_mcq1():
    m, v = rng.choice([2, 4, 6, 10]), rng.randint(2, 10)
    return mcq(f"The kinetic energy (in J) of a ${m}$ kg body moving at ${v}$ m/s is", m * v * v / 2, [m * v, m * v * v, m * v * v / 4], 1, "$K = \\tfrac12 m v^2$")


def w_mcq2():
    p, t = rng.choice([50, 100, 200, 500]), rng.choice([2, 5, 10, 20])
    return mcq(f"A machine does ${p * t}$ J of work in ${t}$ s. Its power (in W) is", p, [p * t, p / 2, p * 2], 2, "$P = W/t$")


def w_mcq3():
    v = rng.choice([10, 20, 30, 40])
    return mcq(f"A car moving at ${v}$ m/s stops after skidding on a road with $\\mu = 0.5$. Taking $g = 10$ m/s$^2$, the skid distance (in m) is",
               v * v / 10, [v * v / 5, v * v / 20, v / 5], 3, "$d = v^2/(2\\mu g)$")


def w_num1():
    m, h = rng.choice([2, 5, 10, 20]), rng.randint(2, 15)
    return numeric(f"The work done (in J) in lifting a ${m}$ kg load slowly through ${h}$ m is (take $g = 10$ m/s$^2$)", m * h * 10, 1, "$W = mgh$")


def w_num2():
    k, x = rng.choice([200, 400, 800]), rng.choice([0.1, 0.2, 0.5])
    return numeric(f"A spring of constant ${k}$ N/m is stretched by ${x}$ m. The energy stored (in J) is", k * x * x / 2, 2, "$U = \\tfrac12 k x^2$")


def c_mcq1():
    i, r = rng.randint(1, 6), rng.choice([2, 5, 10, 20])
    return mcq(f"A current of ${i}$ A flows through a ${r}$ $\\Omega$ resistor. The potential difference (in V) is", i * r, [i + r, r / i, i * r * 2], 1, "$V = IR$")


def c_mcq2():
    r1, r2, eq = rng.choice([(6, 12, 4), (3, 6, 2), (12, 4, 3), (20, 5, 4), (30, 15, 10)])
    return mcq(f"Resistors of ${r1}$ $\\Omega$ and ${r2}$ $\\Omega$ are connected in parallel. The equivalent resistance (in $\\Omega$) is", eq, [r1 + r2, (r1 + r2) / 2, abs(r1 - r2)], 2, "$R = \\frac{R_1R_2}{R_1+R_2}$")


def c_mcq3():
    v, r = rng.choice([(220, 110), (220, 220), (220, 440), (220, 55), (12, 6), (12, 12), (12, 24)])
    return mcq(f"A heater rated for ${v}$ V has a resistance of ${r}$ $\\Omega$. The power it draws (in W) is", v * v / r, [v * r, v / r, v * v / r / 2], 3, "$P = V^2/R$")


def c_num1():
    i, r1, r2 = rng.randint(1, 5), rng.choice([2, 4, 6]), rng.choice([3, 5, 7])
    return numeric(f"A ${i * (r1 + r2)}$ V battery drives current through ${r1}$ $\\Omega$ and ${r2}$ $\\Omega$ resistors in series. The current (in A) is", i, 1, "$I = V / (R_1 + R_2)$")


def c_num2():
    i, r, t = rng.randint(1, 4), rng.choice([2, 5, 10]), rng.choice([10, 30, 60])
    return numeric(f"A current of ${i}$ A flows for ${t}$ s through a ${r}$ $\\Omega$ resistor. The heat produced (in J) is", i * i * r * t, 2, "$H = I^2 R t$")


def o_mcq1():
    v, n = rng.choice([(2, 1.5), (2.5, 1.2), (1.5, 2), (3, 1)])
    return mcq(f"Light travels at ${v}\\times10^8$ m/s in a medium. Taking $c = 3\\times10^8$ m/s, the refractive index is", n, [v, 3 - v, n + 0.5], 1, "$n = c/v$")


def o_mcq2():
    u, f, v = rng.choice([(-30, 20, 60), (-40, 20, 40), (-60, 30, 60), (-20, 10, 20), (-15, 10, 30), (-45, 30, 90)])
    return mcq(f"A convex lens of focal length ${f}$ cm forms the image of an object placed ${-u}$ cm in front of it. The image distance (in cm) is",
               v, [-v, f + u, (f - u) / 2], 2, "$\\frac1v - \\frac1u = \\frac1f$")


def o_mcq3():
    n, c = rng.choice([("2", 30), ("\\sqrt{2}", 45), ("\\tfrac{2}{\\sqrt{3}}", 60)])
    return mcq(f"The refractive index of a medium with respect to air is ${n}$. Its critical angle (in degrees) is", c, [90 - c, 90, 37], 3, "$\\sin C = 1/n$")


def o_num1():
    f = rng.choice([5, 8, 10, 20, 25, 40, 50])
    return numeric(f"The power (in dioptre) of a lens of focal length ${f}$ cm is", 100 / f, 1, "$P = 100/f(\\text{cm})$")


def o_num2():
    u, f, v = rng.choice([(-30, 20, 60), (-40, 20, 40), (-60, 30, 60), (-15, 10, 30), (-45, 30, 90), (-20, 10, 20)])
    return numeric(f"A convex lens of focal length ${f}$ cm forms an image of an object ${-u}$ cm away. The magnitude of the magnification is",
                   v / -u, 3, "$m = v/u$")


# ---- Mathematics ------------------------------------------------------------------------------

def q_mcq1():
    a, k = rng.choice([1, 2, 3]), rng.choice([-4, -3, -2, 2, 3, 4, 5])
    b, c = -a * k, rng.randint(1, 9)
    return mcq(f"The sum of the roots of ${a}x^2 {b:+}x {c:+} = 0$ is", k, [-k, k + 1, c], 1, "Sum $= -b/a$")


def q_mcq2():
    a, b, c = rng.randint(1, 4), rng.randint(-8, 8), rng.randint(-5, 5)
    d = b * b - 4 * a * c
    return mcq(f"The discriminant of ${a}x^2 {b:+}x {c:+} = 0$ is", d, [b * b + 4 * a * c, b * b - 2 * a * c, -d], 2, "$D = b^2 - 4ac$")


def q_mcq3():
    m = rng.randint(2, 9)
    return mcq(f"If $x^2 - kx + {m * m} = 0$ has equal roots and $k > 0$, then $k$ is", 2 * m, [m, m * m, 4 * m], 3, "$D = 0 \\Rightarrow k^2 = 4c$")


def q_num1():
    a = rng.choice([1, 2, 3, 4]); p = rng.randint(2, 9)
    return numeric(f"The product of the roots of ${a}x^2 + 5x + {a * p} = 0$ is", p, 1, "Product $= c/a$")


def q_num2():
    s, p = rng.randint(3, 9), rng.randint(1, 12)
    return numeric(f"If $\\alpha + \\beta = {s}$ and $\\alpha\\beta = {p}$, find $\\alpha^2 + \\beta^2$.", s * s - 2 * p, 2, "$(\\alpha+\\beta)^2 - 2\\alpha\\beta$")


def s_mcq1():
    a, d, n = rng.randint(1, 9), rng.randint(2, 7), rng.randint(5, 20)
    return mcq(f"The ${n}$th term of the AP ${a}, {a + d}, {a + 2 * d}, \\dots$ is", a + (n - 1) * d, [a + n * d, a + (n - 2) * d, a * n], 1, "$a_n = a + (n-1)d$")


def s_mcq2():
    a, d, n = rng.randint(1, 6), rng.randint(2, 5), rng.randint(6, 16)
    return mcq(f"The sum of the first ${n}$ terms of the AP ${a}, {a + d}, {a + 2 * d}, \\dots$ is", n * (2 * a + (n - 1) * d) // 2,
               [n * (2 * a + n * d) // 2, n * (a + (n - 1) * d), n * a], 2, "$S_n = \\tfrac n2 (2a + (n-1)d)$")


def s_mcq3():
    a, r, s = rng.choice([(4, "\\tfrac12", 8), (6, "\\tfrac13", 9), (10, "\\tfrac12", 20), (8, "\\tfrac23", 24), (12, "\\tfrac13", 18), (5, "\\tfrac12", 10)])
    return mcq(f"The sum to infinity of the GP with first term ${a}$ and common ratio ${r}$ is", s, [a * 2, s + a, s / 2], 3, "$S_\\infty = a/(1-r)$")


def s_num1():
    a, d, n = rng.randint(2, 8), rng.randint(2, 6), rng.randint(10, 40)
    return numeric(f"How many terms of the AP ${a}, {a + d}, {a + 2 * d}, \\dots$ are needed to reach the term ${a + (n - 1) * d}$?", n, 2, "$a_n = a + (n-1)d$")


def s_num2():
    n = rng.randint(10, 60)
    return numeric(f"The sum of the first ${n}$ natural numbers is", n * (n + 1) // 2, 1, "$\\tfrac{n(n+1)}{2}$")


def d_mcq1():
    n, a = rng.randint(3, 6), rng.randint(1, 3)
    return mcq(f"If $f(x) = x^{n}$, then $f'({a})$ equals", n * a ** (n - 1), [a ** n, n * a ** n, (n - 1) * a ** (n - 1)], 1, "$f'(x) = n x^{n-1}$")


def d_mcq2():
    a, b, c, k = rng.randint(1, 5), rng.randint(-6, 6), rng.randint(1, 9), rng.randint(1, 5)
    return mcq(f"For $f(x) = {a}x^2 {b:+}x {c:+}$, the value of $f'({k})$ is", 2 * a * k + b, [a * k + b, 2 * a * k, 2 * a * k - b], 2, "$f'(x) = 2ax + b$")


def d_mcq3():
    a, k, c = rng.randint(1, 4), rng.randint(1, 5), rng.randint(10, 30)
    return mcq(f"The minimum value of ${a}x^2 {-2 * a * k:+}x {c:+}$ is", c - a * k * k, [c + a * k * k, c - 2 * a * k * k, -a * k * k], 3, "At $x = -b/2a$")


def d_num1():
    k, c = rng.randint(1, 5), rng.randint(1, 9)
    return numeric(f"The slope of the tangent to $y = x^3 + {c}x$ at $x = {k}$ is", 3 * k * k + c, 2, "$y' = 3x^2 + c$")


def d_num2():
    b = rng.choice([4, 6, 8, 10, 12, 14])
    return numeric(f"The maximum value of $-x^2 + {b}x$ is", b * b // 4, 3, "At $x = b/2$")


TRUE_FALSE = {
    "Kinematics": [("Velocity is a vector quantity.", 1), ("Speed can be negative.", 0), ("Acceleration is the rate of change of velocity.", 1),
                   ("Displacement is always equal to distance.", 0), ("A body can have zero velocity and non-zero acceleration at an instant.", 1),
                   ("The area under a velocity-time graph gives displacement.", 1)],
    "Laws of Motion": [("An object in equilibrium has zero net force.", 1), ("Action and reaction act on the same body.", 0), ("Friction always opposes relative motion.", 1),
                       ("Mass changes with location.", 0), ("Inertia depends on mass.", 1), ("Momentum is a scalar quantity.", 0)],
    "Work, Energy and Power": [("Work is a scalar quantity.", 1), ("Power is the rate of doing work.", 1), ("Work done by a centripetal force is non-zero.", 0),
                               ("Kinetic energy can be negative.", 0), ("A conservative force has zero work over a closed path.", 1), ("The joule is the unit of power.", 0)],
    "Current Electricity": [("Resistors in series carry the same current.", 1), ("Resistors in parallel have the same potential difference.", 1), ("Resistance does not depend on temperature.", 0),
                            ("Current is a vector quantity.", 0), ("An ammeter is connected in series.", 1), ("A voltmeter has very low resistance.", 0)],
    "Ray Optics": [("A concave mirror can form a real image.", 1), ("A convex lens always forms a virtual image.", 0), ("Total internal reflection needs light going from a denser to a rarer medium.", 1),
                   ("A plane mirror forms a real image.", 0), ("The focal length of a lens depends on the surrounding medium.", 1), ("Violet light has a lower refractive index than red in glass.", 0)],
    "Quadratic Equations": [("A quadratic has at most two real roots.", 1), ("If $D < 0$ the roots are real.", 0), ("If $D = 0$ the roots are equal.", 1),
                            ("The sum of the roots is $c/a$.", 0), ("Complex roots of real coefficients occur in conjugate pairs.", 1), ("Every quadratic has two distinct real roots.", 0)],
    "Sequences and Series": [("The terms of an AP differ by a constant.", 1), ("The terms of a GP differ by a constant.", 0), ("An infinite GP with $|r| < 1$ has a finite sum.", 1),
                             ("The sum of the first $n$ natural numbers is $n(n+1)/2$.", 1), ("A sequence that is both AP and GP must be constant.", 1), ("Every AP is also a GP.", 0)],
    "Differentiation": [("The derivative of a constant is zero.", 1), ("$\\frac{d}{dx}(\\sin x) = -\\cos x$.", 0), ("A function differentiable at a point is continuous there.", 1),
                        ("A continuous function is always differentiable.", 0), ("$\\frac{d}{dx}(e^x) = e^x$.", 1), ("At a local maximum, $f'(x) = 0$ for a differentiable $f$.", 1)],
}

GENERATORS = {
    "Kinematics": ([k_mcq1, k_mcq2, k_mcq3], [k_num1, k_num2]),
    "Laws of Motion": ([l_mcq1, l_mcq2, l_mcq3], [l_num1, l_num2]),
    "Work, Energy and Power": ([w_mcq1, w_mcq2, w_mcq3], [w_num1, w_num2]),
    "Current Electricity": ([c_mcq1, c_mcq2, c_mcq3], [c_num1, c_num2]),
    "Ray Optics": ([o_mcq1, o_mcq2, o_mcq3], [o_num1, o_num2]),
    "Quadratic Equations": ([q_mcq1, q_mcq2, q_mcq3], [q_num1, q_num2]),
    "Sequences and Series": ([s_mcq1, s_mcq2, s_mcq3], [s_num1, s_num2]),
    "Differentiation": ([d_mcq1, d_mcq2, d_mcq3], [d_num1, d_num2]),
}


def multi(topic, k):
    chosen = rng.sample(TRUE_FALSE[topic], 4)
    if not any(t for _, t in chosen) or all(t for _, t in chosen):
        return None
    opts = [s for s, _ in chosen]
    answer = ",".join("ABCD"[i] for i, (_, t) in enumerate(chosen) if t)
    return {"qtype": "mcq_multi", "difficulty": rng.choice([2, 2, 3]), "text": f"Which of the following statements on {topic} are correct? (demo set {k})",
            "opt_a": opts[0], "opt_b": opts[1], "opt_c": opts[2], "opt_d": opts[3], "answer": answer,
            "solution": "Check each statement against the definition."}


# ---- matrix match and paragraph demos (Kinematics and Quadratic Equations only) ----
def kin_matrix():
    for _ in range(50):
        u, a, t = rng.randint(2, 9), rng.randint(1, 4), rng.randint(2, 5)
        s_ = u * t + a * t * t / 2
        vals = [u + a * t, s_, s_ / t, a * t]
        if len(set(vals)) == 4:
            break
    left = [f"Velocity after ${t}$ s", f"Displacement in ${t}$ s", f"Average velocity over ${t}$ s", f"Change in velocity in ${t}$ s"]
    order = list(range(4))
    rng.shuffle(order)  # order[j] = which left item column II entry j answers
    right = [f"${num(vals[i])}$ {'m' if i == 1 else 'm/s'}" for i in order]
    pairs = {i: "PQRS"[order.index(i)] for i in range(4)}
    return {"qtype": "matrix", "difficulty": rng.choice([2, 3]),
            "text": f"A particle starts with speed ${u}$ m/s and a uniform acceleration of ${a}$ m/s$^2$. Match the quantities in Column I with Column II.",
            "left": left, "right": right, "answer": ";".join(f"{'ABCD'[i]}-{pairs[i]}" for i in range(4)),
            "solution": "Use $v=u+at$ and $s=ut+\\frac12 at^2$."}


def quad_matrix():
    for _ in range(50):
        pairs = [(rng.randint(1, 6), rng.randint(1, 6)) for _ in range(4)]
        sums = [p + q for p, q in pairs]
        if len(set(sums)) == 4:
            break
    order = list(range(4))
    rng.shuffle(order)
    left = [f"$x^2-{p + q}x+{p * q}=0$" for p, q in pairs]
    right = [f"${sums[i]}$" for i in order]
    return {"qtype": "matrix", "difficulty": 2,
            "text": "Match each equation in Column I with the sum of its roots in Column II.", "left": left, "right": right,
            "answer": ";".join(f"{'ABCD'[i]}-{'PQRS'[order.index(i)]}" for i in range(4)),
            "solution": "The sum of the roots of $x^2-bx+c=0$ is $b$."}


def kin_paragraph():
    a, t = rng.randint(2, 6), rng.randint(3, 8)
    return {"text": f"A car starts from rest and moves in a straight line with a constant acceleration of ${a}$ m/s$^2$ for ${t}$ s. It then moves at the speed it has reached.",
            "questions": [
                {"qtype": "numerical", "difficulty": 1, "text": "Find the speed of the car after the first stage in m/s.", "answer": num(a * t), "solution": "$v=at$"},
                {"qtype": "numerical", "difficulty": 2, "text": "Find the distance covered in the first stage in m.", "answer": num(a * t * t / 2), "solution": "$s=\\frac12 at^2$"},
                {"qtype": "mcq_single", "difficulty": 2, "text": "How far does the car go in the next ${t}$ s at constant speed?".replace("${t}", f"${t}"),
                 "opt_a": f"${a * t * t}$ m", "opt_b": f"${a * t * t // 2 + 1}$ m", "opt_c": f"${a * t}$ m", "opt_d": f"${2 * a * t * t}$ m",
                 "answer": "A", "solution": "Distance $= vt$."}]}


def quad_paragraph():
    p, q = rng.randint(1, 7), rng.randint(2, 9)
    return {"text": f"Let $\\alpha$ and $\\beta$ be the roots of $x^2-{p + q}x+{p * q}=0$.",
            "questions": [
                {"qtype": "numerical", "difficulty": 1, "text": "Find $\\alpha+\\beta$.", "answer": num(p + q), "solution": "Sum of roots."},
                {"qtype": "numerical", "difficulty": 1, "text": "Find $\\alpha\\beta$.", "answer": num(p * q), "solution": "Product of roots."},
                {"qtype": "numerical", "difficulty": 3, "text": "Find $\\alpha^2+\\beta^2$.", "answer": num(p * p + q * q), "solution": "$(\\alpha+\\beta)^2-2\\alpha\\beta$"}]}


EXTRAS = {"Kinematics": (kin_matrix, kin_paragraph), "Quadratic Equations": (quad_matrix, quad_paragraph)}


def fill_extras(conn, ws_id, topic_ids, n_matrix=6, n_paragraphs=4):
    added = 0
    for topic, (matrix_gen, para_gen) in EXTRAS.items():
        if topic not in topic_ids:
            continue
        for gen, target, kind in ((matrix_gen, n_matrix, "q"), (para_gen, n_paragraphs, "p")):
            made, tries = 0, 0
            while made < target and tries < target * 30:
                tries += 1
                item = gen()
                try:
                    if kind == "q":
                        engine.add_question(conn, ws_id, dict(item, topic_id=topic_ids[topic]))
                    else:
                        engine.create_passage(conn, ws_id, dict(item, topic_id=topic_ids[topic]))
                    made += 1
                    added += 1
                except engine.EngineError:
                    pass
    return added


def fill(conn, ws_id, topic_ids, n_mcq=14, n_num=8, n_multi=5):
    added = 0
    for topic, (mcqs, nums) in GENERATORS.items():
        if topic not in topic_ids:
            continue
        plan = [(mcqs, n_mcq), (nums, n_num)]
        for gens, target in plan:
            made, tries = 0, 0
            while made < target and tries < target * 40:
                tries += 1
                q = gens[tries % len(gens)]()
                q["topic_id"] = topic_ids[topic]
                try:
                    engine.add_question(conn, ws_id, q)
                    made += 1
                    added += 1
                except engine.EngineError:
                    pass
        made, tries = 0, 0
        while made < n_multi and tries < 200:
            tries += 1
            q = multi(topic, made + 1)
            if not q:
                continue
            q["topic_id"] = topic_ids[topic]
            try:
                engine.add_question(conn, ws_id, q)
                made += 1
                added += 1
            except engine.EngineError:
                pass
    return added + fill_extras(conn, ws_id, topic_ids)


def open_institute(slug, name="Demo institute"):
    """The demo institute's database, created (with a one-year licence for all exams) when it is missing."""
    cc = control.connect()
    control.init(cc)
    if not control.institute(cc, slug):
        control.add_institute(cc, slug, name, (control.today_ist() + timedelta(days=365)).isoformat(),
                              list(control.EXAMS), actor="seed_demo")
        cc.commit()
    cc.close()
    if not tenancy.exists(slug):
        password = tenancy.create(slug, "admin", os.environ.get("QRAFTED_ADMIN_PASSWORD"))
        print(f"Institute {slug}: admin account 'admin', password {password}")
    conn = tenancy.connect(slug)
    db.init_db(conn, create_admin=False)
    return conn


def control_exams(slug):
    cc = control.connect()
    try:
        return control.institute(cc, slug)["licence"]["exams"]
    finally:
        cc.close()


def main():
    parser = argparse.ArgumentParser(description="Fill an institute with demo teachers and questions.")
    parser.add_argument("--institute", default="demo", help="institute code (default demo)")
    parser.add_argument("--name", default="Demo institute", help="the institute's name when it is created")
    args = parser.parse_args()
    conn = open_institute(args.institute, args.name)
    for name in ("Batch A", "Batch B"):
        conn.execute("INSERT OR IGNORE INTO batches (name) VALUES (?)", (name,))
    # The demo chapters are master syllabus topics (the institute's exams decide which are available).
    syllabus.sync_institute(conn, control_exams(args.institute))
    topic_ids = {}
    for ch, key in MASTER.items():
        row = conn.execute("SELECT id FROM topics WHERE master_key = ? AND active = 1", (key,)).fetchone()
        if row:
            topic_ids[ch] = row["id"]
    demo = [("phys.a", "Ravi Sharma", "Physics", "Batch A"), ("maths.a", "Meera Iyer", "Mathematics", "Batch A"),
            ("phys.b", "Anil Kulkarni", "Physics", "Batch B")]
    for username, name, subject, batch in demo:
        row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        uid = row["id"] if row else db.create_user(conn, username, name, "demo-pass-1", "teacher")
        srow = conn.execute("SELECT id FROM subjects WHERE name = ?", (subject,)).fetchone()
        if not srow:  # not in this institute's exams
            continue
        sid = srow["id"]
        bid = conn.execute("SELECT id FROM batches WHERE name = ?", (batch,)).fetchone()["id"]
        conn.execute("INSERT OR IGNORE INTO workspaces (teacher_id, subject_id, batch_id) VALUES (?, ?, ?)", (uid, sid, bid))
        ws = conn.execute("SELECT id FROM workspaces WHERE subject_id = ? AND batch_id = ?", (sid, bid)).fetchone()["id"]
        has = conn.execute("SELECT COUNT(*) FROM questions WHERE workspace_id = ?", (ws,)).fetchone()[0]
        if batch == "Batch A" and not has:
            print(f"{subject} / {batch}: added {fill(conn, ws, {c: topic_ids[c] for c in CHAPTERS[subject] if c in topic_ids})} demo questions")
    conn.commit()
    print(f"Institute code: {args.institute}")
    print("Demo teachers: phys.a, maths.a, phys.b   password: demo-pass-1")


if __name__ == "__main__":
    main()
