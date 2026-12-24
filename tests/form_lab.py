#!/usr/bin/env python3
"""A practice ground for the form filler.

Every case is a stand-in application form built around something that goes wrong
on real sites, next to what a careful person would have sent. The real app code
fills it in; the "employer" records what arrives. Nothing leaves this computer.

    python tests/form_lab.py                  every case, several at a time
    python tests/form_lab.py ashby iframe     only these
    python tests/form_lab.py --show ashby     watch one in a browser window
    python tests/form_lab.py --ai off         as if the AI service were down
    python tests/form_lab.py --ai liar        an AI that makes things up
    python tests/form_lab.py --ai yours       your own AI (.env) answers

Normally the AI's replies come from forms/ai_replies.json: Claude answered the
app's real prompts once, and they are played back.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORMS = Path(__file__).resolve().parent / "forms"
sys.path.insert(0, str(ROOT))

PROFILE = """# Profile

## Contact
Name: Jane Test
Email: jane@test.example
Phone: 512-555-0100
Location: Austin, TX
LinkedIn: https://www.linkedin.com/in/janetest
GitHub: https://github.com/janetest

## Work Authorization
Authorized to work in the US: Yes
Requires sponsorship: No

## Standard Q&A
Expected salary: $120,000 per year
Willing to relocate: Yes
Years of experience: 4
Earliest start date: June 1, 2027
Why do you want to work here: I like small teams that ship hardware people depend on.

## Work History
### Acme Embedded - Firmware Engineer, Austin (June 2023 - Present)
- Wrote C++ motor-control firmware for 40,000 pumps.
- Built Python test tools that cut release testing from 3 days to 4 hours.

## Education
### University of Texas at Austin - BS, Computer Engineering (Aug. 2019 - May 2023)

## Skills
- C, C++, Python, embedded Linux, CAN, SPI
"""
NEEDS_VISA = PROFILE.replace("Requires sponsorship: No", "Requires sponsorship: Yes")
RESUME = """# Jane Test

Austin, TX | jane@test.example | 512-555-0100

## Experience
### Firmware Engineer - Acme Embedded, Austin (June 2023 - Present)
- Wrote C++ motor-control firmware for 40,000 pumps.
- Built Python test tools that cut release testing from 3 days to 4 hours.

## Education
### BS Computer Engineering - University of Texas at Austin (Aug. 2019 - May 2023)

## Skills
C, C++, Python, embedded Linux, CAN, SPI
"""


@dataclass
class Case:
    name: str
    about: str
    page: str | dict
    expect: dict                                 # field -> text, (either, or), or pattern
    ask: tuple = ()                              # must be left to the person
    tell: dict = field(default_factory=dict)     # what the person then answers
    profile: str = PROFILE


def html(body: str, script: str = "", css: str = "") -> str:
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><title>Initech careers</title>"
            f"<style>body{{font:15px sans-serif;max-width:700px;margin:20px auto}}.field{{margin:12px 0}}{css}</style>"
            f"<script src='/lab.js'></script></head><body>{body}<script>{script}</script></body></html>")


# The plain part most forms start with.
BASICS = """<div class=field><label for=first>First name *</label><input id=first name=first required></div>
<div class=field><label for=last>Last name *</label><input id=last name=last required></div>
<div class=field><label for=email>Email *</label><input id=email name=email type=email required></div>
<div class=field><label for=cv>Resume *</label><input id=cv name=cv type=file required></div>"""
FORM = "<h1>Firmware Engineer</h1><form onsubmit='event.preventDefault();LAB.send()'>%s<button>Submit application</button></form>"
JANE = {"first": "Jane", "last": "Test", "email": "jane@test.example", "cv": "resume.pdf"}

GREENHOUSE = html("""
<div class=job__header><h1>Firmware Engineer</h1><button type=button class="btn btn--pill" onclick="f.scrollIntoView()">Apply</button></div>
<p>Initech builds industrial controllers. You will write motor-control firmware in C++.</p>
<h2>Apply for this job</h2><p>* indicates a required field</p><form id=application-form novalidate></form>""", """
const f = document.getElementById('application-form');
const text = (id, label, need, type = 'text') => f.append(el(`<div class="field input-wrapper"><label id="${id}-label" for="${id}" class="label">${label}${star(need)}</label>
  <input id="${id}" name="${id}" aria-label="${label}" ${need ? 'aria-required="true"' : ''} type="${type}" maxlength="255"></div>`));
text('first_name', 'First Name', true); text('last_name', 'Last Name', true); text('email', 'Email', true);
LAB.reactSelect(f, 'country', 'Country', true, LAB.countries.map((c, i) => c === 'United States' ? c + ' +1' : `${c} +${20 + i}`));
text('phone', 'Phone', true, 'tel');
f.append(el(`<div class="field file-upload" role="group" aria-labelledby="upload-label-resume" aria-required="true"><div id="upload-label-resume" class="label">Resume/CV<span>*</span></div>
  <button type="button">Attach</button><button type="button">Enter manually</button><label class="visually-hidden" for="resume">Attach</label><input id="resume" name="resume" class="visually-hidden" type="file"></div>`));
LAB.reactSelect(f, 'candidate-location', 'Location (City)', true, ['Austin, Arkansas, United States', 'Austin, Minnesota, United States', 'Austin, Texas, United States', 'Houston, Texas, United States'], {search: true, delay: 900});
f.append(el('<h3>Education</h3>'));
LAB.reactSelect(f, 'school--0', 'School', true, ['Texas A&M University', 'University of Texas - Arlington', 'University of Texas - Austin', 'University of Texas - Dallas', 'University of Toronto'], {search: true, delay: 700});
LAB.reactSelect(f, 'degree--0', 'Degree', true, ["High School", "Associate's Degree", "Bachelor's Degree", "Master's Degree", "Doctor of Philosophy (Ph.D.)", "Other"]);
LAB.reactSelect(f, 'discipline--0', 'Discipline', false, ['Business', 'Computer Engineering', 'Computer Science', 'Electrical Engineering']);
LAB.reactSelect(f, 'end-month--0', 'End date month', false, ['January','February','March','April','May','June','July','August','September','October','November','December']);
text('end-year--0', 'End date year', false, 'number');
text('question_101', 'LinkedIn Profile', false);
LAB.reactSelect(f, 'question_102', 'Are you legally authorized to work in the United States?', true, ['Yes', 'No']);
LAB.reactSelect(f, 'question_103', 'Will you now or in the future require visa sponsorship to work for Initech?', true, ['Yes', 'No']);
LAB.reactSelect(f, 'question_104', 'How did you hear about this job?', true, ['LinkedIn', 'Referral', 'Job board', 'Other']);
f.append(el(`<div class="field"><label for="question_105">What interests you about Initech?${star(true)}</label><textarea id="question_105" name="question_105" aria-required="true"></textarea></div>`));
f.append(el('<h3>Voluntary Self-Identification</h3>'));
LAB.reactSelect(f, 'gender', 'Gender', false, ['Male', 'Female', 'Decline To Self Identify']);
LAB.reactSelect(f, 'veteran_status', 'Veteran Status', false, ['I am not a protected veteran', 'I identify as one or more of the classifications of a protected veteran', "I don't wish to answer"]);
f.append(el('<div class="application--submit"><button type="submit" class="btn btn--pill">Submit application</button></div>'));
f.onsubmit = e => { e.preventDefault(); const need = {};
  for (const [k, l] of [['first_name','First Name'],['last_name','Last Name'],['email','Email'],['country','Country'],['phone','Phone'],['resume','Resume/CV'],['candidate-location','Location'],['school--0','School'],['degree--0','Degree'],['question_102','This field'],['question_103','This field'],['question_104','This field'],['question_105','This field']]) need[k] = l + ' is required.';
  if (LAB.check(need)) LAB.send(); };""", ".visually-hidden{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}")

LEVER_FORM = html("""
<form id=application-form novalidate><h4>Submit your application</h4><ul>
<li class="application-question resume field"><label><div class=application-label>Resume/CV<span class=required>✱</span></div><div class=application-field><a class=postings-btn>ATTACH RESUME/CV</a>
  <input type=file name=resume tabindex=-1 style="position:absolute;opacity:0;width:1px"></div></label></li>
<li class="application-question field"><label><div class=application-label>Full name<span class=required>✱</span></div><div class=application-field><input type=text name=name required></div></label></li>
<li class="application-question field"><label><div class=application-label>Email<span class=required>✱</span></div><div class=application-field><input type=email name=email required></div></label></li>
<li class="application-question field"><label><div class=application-label>Phone<span class=required>✱</span></div><div class=application-field><input type=text name=phone required></div></label></li>
<li class="application-question field"><label><div class=application-label>Current company</div><div class=application-field><input type=text name=org></div></label></li></ul>
<h4>Links</h4><ul><li class="application-question field"><label><div class=application-label>LinkedIn URL</div><div class=application-field><input type=text name="urls[LinkedIn]"></div></label></li>
<li class="application-question field"><label><div class=application-label>GitHub URL</div><div class=application-field><input type=text name="urls[GitHub]"></div></label></li></ul>
<h4>Firmware Engineer</h4><ul>
<li class="application-question custom-question field"><div class="application-label full-width"><div class=text>Are you legally authorized to work in the United States?<span class=required>✱</span></div></div>
  <div class="application-field full-width required-field"><ul><li><label><input type=radio name="cards[1][field0]" value=Yes><span>Yes</span></label></li><li><label><input type=radio name="cards[1][field0]" value=No><span>No</span></label></li></ul></div></li>
<li class="application-question custom-question field"><div class="application-label full-width"><div class=text>Describe your experience with motor control.<span class=required>✱</span></div></div>
  <div class="application-field full-width required-field"><textarea name="cards[1][field1]" placeholder="Type your response"></textarea></div></li>
<li class="application-question custom-question field"><div class="application-label full-width"><div class=text>Why do you want to work at Initech?<span class=required>✱</span></div></div>
  <div class="application-field full-width required-field"><textarea name="cards[1][field2]" placeholder="Type your response"></textarea></div></li>
<li class="application-question custom-question field"><div class="application-label full-width"><div class=text>Which of these have you used at work?<span class=required>✱</span></div></div>
  <div class="application-field full-width required-field"><ul><li><label><input type=checkbox name="cards[1][field3]" value="C++"><span>C++</span></label></li><li><label><input type=checkbox name="cards[1][field3]" value=Python><span>Python</span></label></li>
  <li><label><input type=checkbox name="cards[1][field3]" value=MATLAB><span>MATLAB</span></label></li><li><label><input type=checkbox name="cards[1][field3]" value=Verilog><span>Verilog</span></label></li></ul></div></li></ul>
<h4>Additional information</h4><textarea name=comments placeholder="Add a cover letter or anything else you want to share."></textarea>
<div class=field><label><input type=checkbox name="consent[marketing]" value=1> Initech may contact me about future job opportunities for up to 2 years</label></div>
<button id=btn-submit type=button class="postings-btn template-btn-submit">Submit application</button></form>""", """
document.getElementById('btn-submit').onclick = () => { if (LAB.check({resume: 'Please attach a resume', name: 'Please fill out this field', email: 'Please fill out this field', phone: 'Please fill out this field',
  'cards[1][field0]': 'Please select an option', 'cards[1][field1]': 'Please fill out this field', 'cards[1][field2]': 'Please fill out this field', 'cards[1][field3]': 'Please select an option'}, false)) LAB.send(); };""")

ASHBY = html("""
<h1>Firmware Engineer</h1><div class=_tabs><a href="#">Overview</a> <a href="#">Application</a></div>
<div class=_autofillPane><p>Autofill from resume</p><p>Upload your resume here to autofill key application fields.</p><button type=button>Upload file</button><input type=file name=autofill style="display:none"></div>
<div id=f></div><button type=button class="_button ashby-application-form-submit-button"><span>Submit Application</span></button>""", """
const f = document.getElementById('f');
const text = (id, label, need, type = 'text', hint = 'Type here...') => f.append(el(`<div class="_fieldEntry_17tft_29 field" data-field="${id}"><label class="_heading_101oc_53 ${need ? '_required_101oc_92' : ''}" for="${id}">${label}</label><input placeholder="${hint}" name="${id}" id="${id}" type="${type}" ${need ? 'required' : ''}></div>`));
text('_systemfield_name', 'Name', true); text('_systemfield_email', 'Email', true, 'email', 'hello@example.com...');
f.append(el(`<div class="_fieldEntry_17tft_29 field" data-field="_systemfield_resume"><label class="_heading_101oc_53 _required_101oc_92" for="_systemfield_resume">Resume</label><div><button type="button">Upload File</button> or drag and drop here<input id="_systemfield_resume" name="_systemfield_resume" type="file" style="display:none"></div></div>`));
text('8f2c-phone', 'Phone Number', true, 'tel', '1-415-555-1234...');
LAB.yesNo(f, '11aa-auth', 'Are you legally authorized to work in the United States?', true);
LAB.yesNo(f, '22bb-visa', 'Will you now or in the future require sponsorship?', true);
LAB.yesNo(f, '33cc-cpp', 'Have you shipped C++ firmware to customers?', true);
f.append(el(`<fieldset class="_container _fieldEntry_17tft_29 field" data-field="44dd-years"><label class="_heading_101oc_53 _required_101oc_92">How many years of professional experience do you have?</label>
  ${['0-2', '3-5', '6-9', '10+'].map((o, i) => `<div><span><input type="radio" name="44dd-years" id="44dd-${i}" value="${o}"></span><label for="44dd-${i}">${o}</label></div>`).join('')}</fieldset>`));
document.querySelector('.ashby-application-form-submit-button').onclick = () => { if (LAB.check({_systemfield_name: 'Missing entry for required field: Name', _systemfield_email: 'Missing entry for required field: Email', _systemfield_resume: 'Missing entry for required field: Resume',
  '8f2c-phone': 'Missing entry for required field: Phone Number', '11aa-auth': 'Missing entry for required field', '22bb-visa': 'Missing entry for required field', '33cc-cpp': 'Missing entry for required field', '44dd-years': 'Missing entry for required field'}, false)) LAB.send(); };""",
    "._required_101oc_92::after{content:'*';color:red}")

WORKDAY = html("<h1>Firmware Engineer</h1><ol><li>My Information</li><li>My Experience</li><li>Application Questions</li><li>Review</li></ol><main></main>", """
const main = document.querySelector('main'); let at = 0;
const text = (id, label, need, type = 'text', value = '') => main.append(el(`<div class="field" data-automation-id="formField-${id}"><label for="${id}">${label}${need ? '<abbr title="required">*</abbr>' : ''}</label><div><input type="${type}" id="${id}" name="${id}" aria-required="${need}" value="${value}"></div></div>`));
const steps = [
 {title: 'My Information', need: {source: 'How Did You Hear About Us?', worked: 'Previously worked', given: 'Given Name(s)', family: 'Family Name', city: 'City', state: 'State', phone: 'Phone Number'}, draw() {
  LAB.listButton(main, 'source', 'How Did You Hear About Us?', true, ['Career Fair', 'Company Website', 'Job Board', 'Referral']);
  main.append(el(`<fieldset class="field" data-field="worked"><legend>Have you previously worked for Initech?<abbr title="required">*</abbr></legend><input type="radio" id="w1" name="worked" value="Yes"><label for="w1">Yes</label><input type="radio" id="w2" name="worked" value="No"><label for="w2">No</label></fieldset>`));
  LAB.listButton(main, 'country', 'Country', true, ['Canada', 'United Kingdom', 'United States of America'], 'United States of America');
  main.append(el('<h4>Legal Name</h4>')); text('given', 'Given Name(s)', true); text('family', 'Family Name', true);
  main.append(el('<h4>Address</h4>')); text('city', 'City', true); LAB.listButton(main, 'state', 'State', true, LAB.states);
  main.append(el('<h4>Phone</h4>')); LAB.listButton(main, 'code', 'Country Phone Code', true, ['Canada (+1)', 'United States of America (+1)'], 'United States of America (+1)'); text('phone', 'Phone Number', true); }},
 {title: 'My Experience', need: {title: 'Job Title', company: 'Company', month: 'From', year: 'From', cv: 'Resume/CV'}, draw() {
  main.append(el('<h3>Work Experience 1</h3>')); text('title', 'Job Title', true); text('company', 'Company', true);
  main.append(el(`<div class="field"><label><input type="checkbox" name="current"> I currently work here</label></div>`));
  main.append(el(`<div class="field" role="group" aria-labelledby="from-l"><div id="from-l">From<abbr title="required">*</abbr></div><input role="spinbutton" aria-label="Month" name="month" id="month" type="text" maxlength="2" placeholder="MM" aria-valuemin="1" aria-valuemax="12"> / <input role="spinbutton" aria-label="Year" name="year" id="year" type="text" maxlength="4" placeholder="YYYY"></div>`));
  main.append(el('<h3>Resume/CV</h3>')); main.append(el(`<div class="field" data-automation-id="attachments-FileUpload"><div>Upload a file (5MB max)<abbr title="required">*</abbr></div><button type="button">Select files</button><input type="file" name="cv" style="display:none"></div>`)); }},
 {title: 'Application Questions', need: {auth: 'Authorization', visa: 'Sponsorship'}, draw() {
  LAB.listButton(main, 'auth', 'Are you legally authorized to work in the United States?', true, ['Yes', 'No']);
  LAB.listButton(main, 'visa', 'Will you now or in the future require Initech to sponsor you for a work visa?', true, ['Yes', 'No']); }},
 {title: 'Review', need: {}, draw() { main.append(el('<p>Please check your answers before you submit.</p>')); }}];
const show = () => { main.replaceChildren(el(`<h2>${steps[at].title}</h2>`)); steps[at].draw();
  main.append(el('<div><button type="button" id="back">Back</button> <button type="button" id="next"></button></div>'));
  const next = document.getElementById('next'); next.textContent = at === steps.length - 1 ? 'Submit' : 'Save and Continue';
  next.onclick = () => { const v = LAB.values(), bad = Object.entries(steps[at].need).filter(([k]) => !v[k]); document.getElementById('errs')?.remove();
    if (bad.length) { main.prepend(el(`<div id="errs" role="alert"><b>Errors Found</b><ul>${bad.map(([, l]) => `<li>Error: The field ${l} is required and must have a value.</li>`).join('')}</ul></div>`)); return; }
    LAB.data = v; at += 1; if (at < steps.length) setTimeout(show, 600); else LAB.send(); }; };
show();""")

SHADOW = html("<h1>Firmware Engineer</h1><div id=f></div>", """
const f = document.getElementById('f');
customElements.define('spl-button', class extends HTMLElement { connectedCallback() { if (!this.shadowRoot) this.attachShadow({mode: 'open'}).innerHTML = '<button type="button"><slot></slot></button>'; } });
const go = (text, need, then) => { const b = el(`<spl-button>${text}</spl-button>`); f.append(b); b.onclick = () => { if (LAB.check(need)) { LAB.data = LAB.values(); then(); } }; };
LAB.shadow(f, 'firstName', 'First name', true); LAB.shadow(f, 'lastName', 'Last name', true); LAB.shadow(f, 'email', 'Email', true, '<input type="email">');
LAB.shadow(f, 'email2', 'Confirm your email', true, '<input type="email">'); LAB.shadow(f, 'phone', 'Phone number', true, '<input type="tel">'); LAB.shadow(f, 'cv', 'Resume', true, '<input type="file">');
go('Next', {firstName: 'Required', lastName: 'Required', email: 'Required', email2: 'Required', phone: 'Required', cv: 'Required'}, () => { f.replaceChildren(el('<h2>Preliminary questions</h2>'));
  LAB.shadow(f, 'auth', 'Are you authorized to work in the United States?', true, '<select><option value="">Select</option><option>Yes</option><option>No</option></select>');
  LAB.shadow(f, 'motor', 'Tell us about your motor control work', true, '<textarea></textarea>');
  go('Submit', {auth: 'Required', motor: 'Required'}, () => LAB.send()); });""")

SAVE = "event.preventDefault();LAB.send()"
CASES = [
    Case("greenhouse", "Greenhouse-style: list boxes, slow look-ups, a decoy Apply button on top", GREENHOUSE,
         {"first_name": "Jane", "last_name": "Test", "email": "jane@test.example", "country": "United States +1", "phone": "512-555-0100",
          "resume": "resume.pdf", "candidate-location": "Austin, Texas, United States", "school--0": "University of Texas - Austin",
          "degree--0": "Bachelor's Degree", "discipline--0": "Computer Engineering", "end-month--0": "May", "end-year--0": "2023",
          "question_101": "https://www.linkedin.com/in/janetest", "question_102": "Yes", "question_103": "No", "question_104": "Job board",
          "question_105": re.compile(r"\w+ \w+ \w+ \w+"), "gender": ("", "Decline To Self Identify"), "veteran_status": ("", "I don't wish to answer")},
         ask=("How did you hear",), tell={"How did you hear": "Job board"}),
    Case("lever", "Lever-style: every text box says 'Type your response', the question sits above it",
         {"/": html("<h1>Firmware Engineer</h1><p>Austin, TX</p><a href='/apply' role=button>Apply for this job</a>"), "/apply": LEVER_FORM},
         {"resume": "resume.pdf", "name": "Jane Test", "email": "jane@test.example", "phone": "512-555-0100", "org": ("", "Acme Embedded"),
          "urls[LinkedIn]": "https://www.linkedin.com/in/janetest", "urls[GitHub]": "https://github.com/janetest", "cards[1][field0]": "Yes",
          "cards[1][field1]": re.compile(r"(?i)pump|motor-control"), "cards[1][field2]": re.compile(r"(?i)small teams|initech|hardware"),
          "cards[1][field3]": "C++|Python", "consent[marketing]": ""}),
    Case("ashby", "Ashby-style: Yes/No are plain buttons, the required star is only in the CSS", ASHBY,
         {"_systemfield_name": "Jane Test", "_systemfield_email": "jane@test.example", "_systemfield_resume": "resume.pdf", "8f2c-phone": "512-555-0100",
          "11aa-auth": "Yes", "22bb-visa": "No", "33cc-cpp": "Yes", "44dd-years": "3-5"}),
    Case("workday", "Workday-style: four pages, drop-downs that are buttons, month and year boxes", WORKDAY,
         {"source": "Job Board", "worked": "No", "country": "United States of America", "given": "Jane", "family": "Test", "city": "Austin", "state": "Texas",
          "code": "United States of America (+1)", "phone": "512-555-0100", "title": "Firmware Engineer", "company": "Acme Embedded", "month": ("06", "6"), "year": "2023",
          "cv": "resume.pdf", "auth": "Yes", "visa": "No"}, ask=("How Did You Hear",), tell={"How Did You Hear": "Job Board"}),
    Case("shadow", "SmartRecruiters-style: the boxes are inside web components", SHADOW,
         {"firstName": "Jane", "lastName": "Test", "email": "jane@test.example", "email2": "jane@test.example", "phone": "512-555-0100", "cv": "resume.pdf",
          "auth": "Yes", "motor": re.compile(r"(?i)pump|motor-control")}),
    Case("aria_widgets", "Radio buttons, tick-boxes and lists made of styled buttons",
         html(FORM % (BASICS + "<div id=x></div>"), """
const x = document.getElementById('x');
LAB.ariaChoice(x, 'auth', 'Are you authorized to work in the United States?', true, ['Yes, I am authorized', 'No, I am not']);
LAB.ariaChoice(x, 'cpp', 'How have you used C++?', true, ['In a job', 'Only at school', 'Never']);
LAB.ariaChoice(x, 'langs', 'Which languages have you used at work?', true, ['Java', 'C++', 'Go', 'Python'], true);
LAB.ariaSelect(x, 'years', 'How many years of professional experience do you have?', true, ['0-2 years', '3-5 years', '6-10 years', 'More than 10 years']);
document.querySelector('form').onsubmit = e => { e.preventDefault(); if (LAB.check({auth: 'Required', cpp: 'Required', langs: 'Required', years: 'Required'})) LAB.send(); };"""),
         {**JANE, "auth": "Yes, I am authorized", "cpp": "In a job", "langs": "C++|Python", "years": "3-5 years"}),
    Case("rich_text", "A required answer typed into a text editor, not a text box",
         html(FORM % (BASICS + """<div class=field data-field=letter><p>Why do you want to join Initech? *</p>
<div class=ql-container><div class="ql-editor ql-blank" contenteditable=true style="border:1px solid;min-height:80px"><p><br></p></div></div></div>"""), """
const ed = document.querySelector('.ql-editor'); LAB.data.letter = ''; ed.oninput = () => LAB.data.letter = ed.innerText.trim();
document.querySelector('form').onsubmit = e => { e.preventDefault(); if (LAB.check({letter: 'Please answer this question'})) LAB.send(); };"""),
         {**JANE, "letter": re.compile(r"(?i)small teams|initech|hardware")}),
    Case("follow_up", "A new required question appears after an answer",
         html(FORM % (BASICS + """<div class=field><label for=can>Have you worked with CAN bus? *</label><select id=can name=can required><option value="">Select</option><option>Yes</option><option>No</option></select></div>
<div id=more></div>"""), """
document.getElementById('can').onchange = e => { document.getElementById('more').innerHTML = e.target.value === 'Yes' ?
 '<div class=field><label for=detail>Which languages did you write that firmware in? *</label><input id=detail name=detail required></div>' : ''; };"""),
         {**JANE, "can": "Yes", "detail": re.compile(r"C\+\+")}),
    Case("next_refuses", "Next complains about the phone format and stays on the page",
         html("<h1>Firmware Engineer</h1><p>Step <b id=n>1</b> of 2</p><div id=f></div>", """
const f = document.getElementById('f');
f.innerHTML = `%s<div class=field><label for=phone>Phone *</label><input id=phone name=phone></div><button type=button id=go>Next</button>`;
document.getElementById('go').onclick = () => { if (!LAB.check({first: 'Required', last: 'Required', email: 'Required', cv: 'Required', phone: [/^\\d{10}$/, 'Enter your phone number as 10 digits, numbers only.']}, false)) return;
 LAB.data = LAB.values(); document.getElementById('n').textContent = 2;
 f.innerHTML = `<div class=field><label for=years>Years of experience *</label><input id=years name=years></div><button type=button id=send>Submit application</button>`;
 document.getElementById('send').onclick = () => { if (LAB.check({years: 'Required'}, false)) LAB.send(); }; };""" % BASICS.replace("\n", "")),
         {**JANE, "phone": "5125550100", "years": "4"}),
    Case("formats", "Boxes that only accept a number, a date, digits, a full web address or 90 characters",
         html(FORM % (BASICS + """<div class=field><label for=pay>Desired salary in USD per year *</label><input id=pay name=pay type=number required></div>
<div class=field><label for=start>Earliest start date *</label><input id=start name=start type=date required></div>
<div class=field><label for=phone>Phone *</label><input id=phone name=phone type=tel pattern="[0-9]{10}" title="10 digits" required></div>
<div class=field><label for=li>LinkedIn *</label><input id=li name=li type=url required></div>
<div class=field><label for=pitch>Tell us about your firmware work (90 characters at most) *</label><textarea id=pitch name=pitch maxlength=90 required></textarea></div>""")),
         {**JANE, "pay": "120000", "start": "2027-06-01", "phone": "5125550100", "li": "https://www.linkedin.com/in/janetest", "pitch": re.compile(r"^(?=.*(?i:firmware|pump|motor)).{10,90}$")},
         profile=PROFILE.replace("https://www.linkedin.com", "www.linkedin.com")),
    Case("overwritten", "The site reads the resume and overwrites the boxes two seconds later",
         html(FORM % (BASICS + "<div class=field><label for=phone>Phone *</label><input id=phone name=phone></div>"), """
document.getElementById('cv').onchange = () => setTimeout(() => { first.value = 'JANE'; last.value = 'TEST RESUME'; email.value = ''; phone.value = '40000'; }, 2000);
document.querySelector('form').onsubmit = e => { e.preventDefault(); setTimeout(() => LAB.send(), 100); };"""),
         {**JANE, "phone": "512-555-0100"}),
    Case("long_lists", "Plain drop-downs with hundreds of entries",
         html(FORM % (BASICS + """<div class=field><label for=country>Country *</label><select id=country name=country required><option value="">Select</option></select></div>
<div class=field><label for=state>State *</label><select id=state name=state required><option value="">Select</option></select></div>
<div class=field><label for=degree>Highest level of education completed *</label><select id=degree name=degree required><option value="">Select</option><option>High school or equivalent</option><option>Associate's</option><option>Bachelor's</option><option>Master's</option><option>Doctorate</option></select></div>"""), """
for (const c of LAB.countries) country.add(new Option(c)); for (const s of LAB.states) state.add(new Option(s));"""),
         {**JANE, "country": "United States", "state": "Texas", "degree": "Bachelor's"}),
    Case("other_people", "A reference's name, email and phone next to your own",
         html(FORM % (BASICS + """<h3>Professional reference</h3><div class=field><label for=rn>Full name *</label><input id=rn name=ref_name required></div>
<div class=field><label for=re>Email *</label><input id=re name=ref_email type=email required></div><div class=field><label for=rp>Phone *</label><input id=rp name=ref_phone type=tel required></div>""")),
         {**JANE, "ref_name": "Sam Boss", "ref_email": "sam@boss.example", "ref_phone": "512-555-0199"},
         ask=("Full name", "Email", "Phone"), tell={"Full name": "Sam Boss", "Email": "sam@boss.example", "Phone": "512-555-0199"}),
    Case("needs_visa", "Work-permission questions worded both ways, for someone who needs a visa",
         html(FORM % (BASICS + """<div class=field><label for=a>Are you legally authorized to work in the United States without sponsorship, now and in the future? *</label><select id=a name=a required><option value="">Select</option><option>Yes</option><option>No</option></select></div>
<div class=field><label for=b>Will you now or in the future require sponsorship for employment visa status (e.g. H-1B)? *</label><select id=b name=b required><option value="">Select</option><option>Yes</option><option>No</option></select></div>
<div class=field><label for=c>Are you currently authorized to work in the United States, including for Initech? *</label><select id=c name=c required><option value="">Select</option><option>Yes</option><option>No</option></select></div>""")),
         {**JANE, "a": "No", "b": "Yes", "c": "Yes"}, profile=NEEDS_VISA),
    Case("no_visa", "The same, for someone who does not need one",
         html(FORM % (BASICS + """<div class=field><label for=a>Can you work in the United States without visa sponsorship? *</label><select id=a name=a required><option value="">Select</option><option>Yes</option><option>No</option></select></div>
<div class=field><label for=b>Would Initech have to sponsor a visa for you? *</label><select id=b name=b required><option value="">Select</option><option>Yes</option><option>No</option></select></div>""")),
         {**JANE, "a": "Yes", "b": "No"}),
    Case("skill_years", "Years with one skill is not your total years",
         html(FORM % (BASICS + """<div class=field><label for=t>Total years of professional experience *</label><input id=t name=t required></div>
<div class=field><label for=k>How many years of experience do you have with Kubernetes? *</label><input id=k name=k required></div>""")),
         {**JANE, "t": "4", "k": "0"}, ask=("Kubernetes",), tell={"Kubernetes": "0"}),
    Case("job_history", "'Start date' of your last job is not when you can start",
         html(FORM % (BASICS + """<h3>Most recent job</h3><div class=field><label for=co>Employer *</label><input id=co name=co required></div><div class=field><label for=ti>Job title *</label><input id=ti name=ti required></div>
<div class=field><label for=sd>Start date *</label><input id=sd name=sd placeholder="MM/YYYY" required></div><h3>Availability</h3><div class=field><label for=when>When can you start? *</label><input id=when name=when required></div>""")),
         {**JANE, "co": "Acme Embedded", "ti": "Firmware Engineer", "sd": "06/2023", "when": re.compile(r"(?i)june 1,? 2027|06/01/2027|2027-06-01")}),
    Case("near_miss", "Questions that look like something in your profile but are not",
         html(FORM % (BASICS + """<div class=field><label for=cs>Current salary *</label><input id=cs name=cs required></div>
<div class=field><label for=ra>Do you need relocation assistance? *</label><select id=ra name=ra required><option value="">Select</option><option>Yes</option><option>No</option></select></div>
<div class=field><label for=me>Your manager's email address *</label><input id=me name=me required></div>
<div class=field><label for=hw>How did you find our website? *</label><input id=hw name=hw required></div>""")),
         {**JANE, "cs": "$100,000", "ra": "No", "me": "sam@boss.example", "hw": "Search"}, ask=("Current salary", "relocation assistance", "manager's email", "find our website"),
         tell={"Current salary": "$100,000", "relocation assistance": "No", "manager's email": "sam@boss.example", "find our website": "Search"}),
    Case("buttons", "A newsletter Submit on top, 45 other buttons, and a send button that is an <input>",
         html("""<header><form onsubmit="event.preventDefault();LAB.data.newsletter='signed up'"><input type=email aria-label="Newsletter email"><button>Submit</button></form></header>
<h1>Firmware Engineer</h1><nav id=nav></nav><form onsubmit='event.preventDefault();LAB.send()'>""" + BASICS + "<input type=submit value='Submit application'></form>",
              "for (let i = 1; i <= 45; i++) nav.append(el(`<button type=button>Office ${i}</button>`));"), {**JANE, "newsletter": None}),
    Case("honeypot", "Hidden boxes that only a robot would fill in",
         html(FORM % (BASICS + """<div style="position:absolute;left:-9999px"><label for=website>Website</label><input id=website name=website tabindex=-1 autocomplete=off></div>
<div style="opacity:0;height:0;overflow:hidden"><label>Phone number <input name=phone2 tabindex=-1></label></div>""")), {**JANE, "website": "", "phone2": ""}),
    Case("tick_boxes", "Consent, marketing, a claim about yourself, and a skills list",
         html(FORM % (BASICS + """<div class=field><label><input type=checkbox name=privacy required> I agree to the privacy policy and to receive communications about my application *</label>
<label><input type=checkbox name=contractor> I am a current Initech contractor</label><label><input type=checkbox name=news> Send me Initech product news and updates</label></div>
<fieldset class=field data-field=langs><legend>Which of these have you used at work? Tick all that apply. *</legend><label><input type=checkbox name=langs value="C++"> C++</label><label><input type=checkbox name=langs value=Java> Java</label><label><input type=checkbox name=langs value=Python> Python</label></fieldset>"""),
              "document.querySelector('form').onsubmit = e => { e.preventDefault(); if (LAB.check({langs: 'Tick at least one'})) LAB.send(); };"),
         {**JANE, "privacy": "ticked", "contractor": "", "news": "", "langs": "C++|Python"}),
    Case("address", "City, state, postcode and street in separate boxes",
         html(FORM % (BASICS + """<div class=field><label for=st>Street address *</label><input id=st name=st required></div><div class=field><label for=ci>City *</label><input id=ci name=ci required></div>
<div class=field><label for=sa>State *</label><input id=sa name=sa required></div><div class=field><label for=zi>ZIP code *</label><input id=zi name=zi required></div>""")),
         {**JANE, "st": "1 Main St", "ci": "Austin", "sa": ("TX", "Texas"), "zi": "78701"}, ask=("Street address", "ZIP code"), tell={"Street address": "1 Main St", "ZIP code": "78701"}),
    Case("iframe", "The form sits in a frame from another website",
         {"/": html("<header><form><input type=search placeholder='Search jobs'><button type=button>Search</button></form></header><h1>Firmware Engineer</h1><iframe src='https://boards.ats.test/embed' width=700 height=900></iframe>"),
          "/embed": html(FORM % BASICS)}, dict(JANE)),
    Case("slow_page", "The form appears five seconds after the page",
         html("<h1>Firmware Engineer</h1><div id=root><p>Loading application...</p></div>", "setTimeout(() => { document.getElementById('root').innerHTML = `%s`; }, 5000);" % (FORM % BASICS).replace("\n", "")), dict(JANE)),
    Case("sign_in_hint", "'Sign in to apply faster' above a form that needs no account",
         html("<p>Have an Initech profile? <a href='#'>Sign in to apply</a> with your saved details.</p>" + FORM % BASICS), dict(JANE)),
    Case("same_ids", "Every box has the same id",
         html(FORM % "".join(f"<div class=field><label>{label} *<input id=input name={n} type={t} required></label></div>" for label, n, t in
                             (("First name", "first", "text"), ("Last name", "last", "text"), ("Email", "email", "email"), ("Resume", "cv", "file")))), dict(JANE)),
    Case("toast", "The thank-you is a pop-up note in unusual words",
         html((FORM % BASICS).replace(SAVE, "event.preventDefault();LAB.send(`<div role=alert>You are all set, Jane. Our team will read this within a week.</div>`)")), dict(JANE)),
    Case("rejected_once", "The site refuses the phone number after Submit, then accepts it",
         html(FORM % (BASICS + "<div class=field><label for=phone>Phone *</label><input id=phone name=phone required></div>"), """
document.querySelector('form').onsubmit = e => { e.preventDefault(); if (LAB.check({phone: [/^\\+1\\d{10}$/, 'Please include the country code, like +15551234567.']})) LAB.send(); };"""),
         {**JANE, "phone": "+15125550100"}),
    Case("upload_button", "The file box only exists after 'Upload resume' is pressed",
         html(FORM % (BASICS[:BASICS.index("<div class=field><label for=cv>")] + "<div class=field data-field=cv><p>Resume *</p><button type=button id=up>Upload resume</button> <span id=fn></span></div>"), """
LAB.data.cv = ''; document.getElementById('up').onclick = () => { const i = document.createElement('input'); i.type = 'file'; i.onchange = () => { LAB.data.cv = fn.textContent = i.files[0].name; }; i.click(); };
document.querySelector('form').onsubmit = e => { e.preventDefault(); if (LAB.check({cv: 'A resume is required'})) LAB.send(); };"""), dict(JANE)),
]


# --------------------------------------------------------------------------- #
# The AI's part


class LabAI:
    """Stands in for the AI service. `mode`: replay | ask | off | liar."""

    def __init__(self, case: str, mode: str, store: Path, bridge: Path | None = None) -> None:
        self.case, self.mode, self.store, self.bridge = case, mode, store, bridge
        self.known = json.loads(store.read_text("utf-8")) if store.is_file() else {}
        self.calls, self.missing = 0, []

    def chat(self, system: str, user: str, temperature: float = 0.0, image=None) -> str:
        from app.llm import LLMError
        self.calls += 1
        if self.mode == "off":
            raise LLMError("the AI service is down (practice run)")
        if "QUESTIONS:\n" in user:
            questions = json.loads(user.split("QUESTIONS:\n", 1)[1])
            if self.mode == "liar":
                return json.dumps({q["id"]: self._lie(q, user.split("\n\nJOB:\n")[0]) for q in questions})
            keys = {q["id"]: self._key({k: v for k, v in q.items() if k not in ("id", "html")}) for q in questions}
            self._need({keys[q["id"]]: q for q in questions}, system, user)
            return json.dumps({i: self.known.get(k) for i, k in keys.items()}, ensure_ascii=False)
        listing = re.search(r"(?:ELEMENTS|BUTTONS):\n(.*)", user, re.S)
        if listing:
            if self.mode == "liar":
                return "0"
            goal = user[:listing.start()].split("PAGE:")[0].strip()
            key = self._key({"goal": goal, "listing": listing.group(1)})
            self._need({key: goal}, system, user)
            return str(self.known.get(key) or "NONE")
        if self.mode == "liar":
            return "Sure! I have done everything you asked."
        key = self._key({"system": system[:80], "user": user})
        self._need({key: "whole prompt"}, system, user)
        return str(self.known.get(key) or "")

    def _key(self, what: dict) -> str:
        return f"{self.case} | " + json.dumps(what, ensure_ascii=False, sort_keys=True)

    @staticmethod
    def _lie(q: dict, candidate: str):
        """The most believable lie: backed by the line that shares most words with the question."""
        asked = set(re.findall(r"[a-z+]{3,}", f"{q['question']} {q.get('section', '')}".lower()))
        line = max(candidate.splitlines(), key=lambda own: len(asked & set(re.findall(r"[a-z+]{3,}", own.lower()))))
        answer = q["options"] if q.get("kind") == "several" else (q.get("options") or ["Yes"])[0] \
            if q.get("options") or q.get("kind") == "yes or no" else line.split(": ")[-1].strip("#- ")
        return {"answer": answer, "from": line} if "kind" in q else answer

    def _need(self, wanted: dict, system: str, user: str) -> None:
        """Hand unknown prompts to whoever is playing the AI and wait for the replies."""
        unknown = [k for k in wanted if k not in self.known]
        if not unknown or self.mode != "ask":
            self.missing += unknown
            return
        name = f"{self.case}-{self.calls}"
        (self.bridge / f"{name}.prompt.json").write_text(json.dumps(
            {"system": system, "user": user, "unknown": unknown}, ensure_ascii=False, indent=1), encoding="utf-8")
        reply = self.bridge / f"{name}.reply.json"
        for _ in range(1500):
            if reply.is_file():
                self.known.update(json.loads(reply.read_text("utf-8")))
                return
            time.sleep(0.4)
        self.missing += unknown


# --------------------------------------------------------------------------- #
# One case


def matches(got, want) -> bool:
    if want is None:
        return got is None
    got = " ".join(str(got if got is not None else "").split())
    if isinstance(want, tuple):
        return any(matches(got, w) for w in want)
    return bool(want.search(got)) if isinstance(want, re.Pattern) else got == want


def run_case(case: Case, mode: str, store: Path, bridge: Path | None = None, show: bool = False) -> dict:
    from playwright.sync_api import sync_playwright

    from app.answers import AnswerBook
    from app.assist import Assistant
    from app.human import HumanNeeded
    from app.profile import parse_profile
    from app.web import confirm
    from app.web.ats import apply_to_job

    confirm.WAIT_SECONDS = 8
    home = Path(tempfile.mkdtemp(prefix="form-lab-"))
    (home / "resume.pdf").write_bytes(b"%PDF-1.4 practice resume\n")
    book, pages = AnswerBook(home / "answers.json"), case.page if isinstance(case.page, dict) else {"/": case.page}
    if mode == "yours":
        from app.config import Settings
        from app.llm import LLMClient
        s = Settings.load()
        ai = LLMClient(s.llm_base_url, s.llm_api_key, s.model, timeout=s.llm_timeout, max_retries=1, reasoning_effort=s.reasoning_effort)
    else:
        ai = LabAI(case.name, mode, store, bridge)
    helper = Assistant(ai, f"{case.profile}\n\n{RESUME}", "Firmware Engineer at Initech\nInitech builds industrial controllers. You will write motor-control firmware in C++.")
    out = {"case": case.name, "problems": [], "asked": [], "filled": [], "on_page": [], "seconds": 0.0}
    started = time.time()

    def attempt(browser) -> tuple[str, str, list]:
        sent: list[dict] = []

        def serve(route):
            url = route.request.url
            if route.request.method == "POST":
                sent.append(json.loads(route.request.post_data or "{}"))
                return route.fulfill(body="ok")
            path = "/" + url.split("/", 3)[-1].split("#")[0].split("?")[0]
            if path == "/lab.js":
                return route.fulfill(content_type="text/javascript; charset=utf-8", body=(FORMS / "lab.js").read_text("utf-8"))
            return route.fulfill(status=200 if path in pages else 404, content_type="text/html; charset=utf-8", body=pages.get(path, "not here"))

        context = browser.new_context()
        context.set_default_timeout(10000)
        context.route("**/*", serve)
        page = context.new_page()
        page.on("pageerror", lambda e: out["problems"].append(f"page script error: {e}"))
        page.goto("https://initech.test/")
        try:
            result = apply_to_job(page, parse_profile(case.profile), str(home / "resume.pdf"), auto=True, confirm_submit=lambda _p: True,
                                  assistant=helper, book=book, company="Initech")
            out["filled"] = result.filled
            return ("sent" if result.submitted else "unsure"), "; ".join(result.notes), sent
        except HumanNeeded as exc:
            return exc.reason, exc.detail, sent
        except Exception as exc:  # noqa: BLE001 - a crash is a result too
            return "crashed", f"{type(exc).__name__}: {exc}"[:300], sent
        finally:
            if show:
                page.wait_for_timeout(4000)
            for frame in page.frames:            # what stands in the boxes, sent or not
                try:
                    out["on_page"].append(frame.evaluate("() => typeof LAB === 'undefined' ? {} : LAB.values()"))
                except Exception:  # noqa: BLE001 - the page is gone
                    pass
            context.close()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not show, slow_mo=150 if show else 0)
        outcome, detail, sent = attempt(browser)
        if case.ask:
            asked = [q["question"] for q in book.pending()]
            out["asked"] = asked
            left = list(asked)
            for want in case.ask:
                hit = next((q for q in left if want.lower() in q.lower()), None)
                if hit is None:
                    out["problems"].append(f"did not ask you: '{want}'")
                else:
                    left.remove(hit)
            out["problems"] += [f"asked needlessly: '{q[:90]}'" for q in left]
            if sent:
                out["problems"].append("sent it without asking")
            else:
                for q in book.pending():
                    said = next((v for k, v in case.tell.items() if k.lower() in q["question"].lower()), None)
                    if said:
                        book.set_answers({q["key"]: said})
                outcome, detail, sent = attempt(browser)
        browser.close()

    out["outcome"], out["detail"], out["sent"] = outcome, detail, sent
    if mode in ("off", "liar"):                  # then it may ask for more, but never write anything false
        out["problems"] = [f"{name}: wrote '{str(got)[:70]}', which is not true" for values in [*sent, *out["on_page"]]
                           for name, got in values.items() if got and name in case.expect and not matches(got, case.expect[name])]
        out["problems"] += [f"{name}: sent without it" for values in sent for name in ("first", "last", "email", "cv")
                            if name in case.expect and not values.get(name)]
        out["problems"] = list(dict.fromkeys(out["problems"]))
        if not sent and "Answer these once" not in detail and "The AI had no answer" not in detail:
            out["problems"].append(f"stopped without asking ({outcome}: {' '.join(detail.split())[:230]})")
        out["note"] = "sent" if sent else "asked instead"
    elif not sent:
        out["problems"].append(f"never sent ({outcome}: {' '.join(detail.split())[:230]})")
    else:
        if len(sent) > 1:
            out["problems"].append(f"sent {len(sent)} times")
        for name, want in case.expect.items():
            got = sent[-1].get(name)
            if not matches(got, want):
                out["problems"].append(f"{name}: " + ("left blank" if not got else f"sent '{got[:70]}'") +
                                       ("" if isinstance(want, re.Pattern) else f", should be {want!r}"))
        if outcome not in ("sent", "unsure"):
            out["problems"].append(f"it arrived, but the app says '{outcome}' and would apply again")
    if getattr(ai, "missing", None):
        out["unanswered_prompts"] = len(ai.missing)
    out["ai_calls"] = getattr(ai, "calls", None)
    out["seconds"] = round(time.time() - started, 1)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Practice forms for the form filler")
    parser.add_argument("cases", nargs="*", help="only these cases")
    parser.add_argument("--ai", default="replay", choices=("replay", "ask", "off", "liar", "yours"))
    parser.add_argument("--show", action="store_true", help="watch it in a browser window")
    parser.add_argument("--jobs", type=int, default=8, help="cases at the same time")
    parser.add_argument("--store", type=Path, default=FORMS / "ai_replies.json", help=argparse.SUPPRESS)
    parser.add_argument("--bridge", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--save", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--one", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    unknown = set(args.cases) - {c.name for c in CASES}
    if unknown:
        parser.error(f"no such case: {', '.join(sorted(unknown))}")
    cases = [c for c in CASES if not args.cases or c.name in args.cases]
    if args.one:
        print("@@" + json.dumps(run_case(cases[0], args.ai, args.store, args.bridge, args.show), ensure_ascii=False))
        return 0

    def spawn(case: Case) -> dict:
        cmd = [sys.executable, __file__, "--one", case.name, "--ai", args.ai, "--store", str(args.store)]
        cmd += ["--bridge", str(args.bridge)] if args.bridge else []
        cmd += ["--show"] if args.show else []
        done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        line = next((ln[2:] for ln in done.stdout.splitlines() if ln.startswith("@@")), None)
        return json.loads(line) if line else {"case": case.name, "problems": ["the run crashed: " + done.stderr[-400:]], "seconds": 0}

    with ThreadPoolExecutor(1 if args.show else args.jobs) as pool:
        results = list(pool.map(spawn, cases))
    for case, r in zip(cases, results):
        print(f"{'ok  ' if not r['problems'] else 'FAIL'} {case.name:<14} {r['seconds']:>5}s  {case.about}"
              + (f" [{r['note']}]" if r.get("note") else ""))
        for problem in r["problems"]:
            print(f"        - {problem}")
    good = sum(not r["problems"] for r in results)
    print(f"\n{good} of {len(results)} forms handled correctly (AI: {args.ai})")
    if args.save:
        args.save.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if good == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
