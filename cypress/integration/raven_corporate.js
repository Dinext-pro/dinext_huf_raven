import { part, actions, message, editor, watchComposer, sendComposer } from "../support/raven_composer";

const runCorporate = Cypress.env("corporate") ? describe : describe.skip;
const selected = Cypress.env("ravenErpCase");
if (selected && !["read", "update", "race", "delete", "chart"].includes(selected)) {
    throw new Error("Unknown Raven ERP acceptance case: " + selected);
}
const scenario = (key, title, exercise) => {
    if (!selected || selected === key) it(title, exercise);
};

runCorporate("Corporate assistant in the localhost QA channel", () => {
    const endpoint = "raven.api.conversation_extensions.";
    let fixture;
    const channel = () => "/raven/" + part(fixture.workspace) + "/" + part(fixture.channel);
    const openReceipt = (event) => cy.visit(channel() + "?message_id=" + part(event.reply));
    const card = "[data-testid=raven-message-card]";
    const confirm = "[data-testid=raven-action-confirm]";
    const cardFor = (event) => message(event.reply).find(card, { timeout: 120000 }).first();
    const revealCard = (event) => {
        message(event.reply).first().scrollIntoView();
        return cardFor(event).should("be.visible");
    };
    const decisionButton = (event, label) => {
        revealCard(event).contains("button", label, { timeout: 120000 }).scrollIntoView();
        return cardFor(event).contains("button", label, { timeout: 120000 })
            .should("be.visible").and("be.enabled");
    };
    const checkOffer = (event, expected) => cy.call(endpoint + "get_message_card", { message_id: event.reply }).then((view) => {
        expect(event.actions).to.have.length(1);
        const offered = view.actions.find((action) => action.id === event.actions[0]);
        expect(offered).to.include({ status: "Pending", can_decide: true });
        expect(JSON.parse(offered.details)).to.deep.include(expected);
    });

    const ask = (prompt, { keepOpen = false } = {}) => {
        editor().click().type("@" + fixture.botLabel.split(" ").at(-1));
        cy.contains("button", fixture.botLabel).filter(":visible").last().click();
        editor().find('[data-type="userMention"]').should("have.attr", "data-id", fixture.bot);
        editor().then(($editor) => {
            $editor[0].ownerDocument.execCommand("insertText", false, " " + prompt);
        });
        return sendComposer().then((doc) => cy.task("assistantReceipt", { source: doc.name })).then((event) => {
            expect(event.replyChannel).to.equal(fixture.channel);
            expect(event.runProvider).to.equal("DinextYandexAI");
            expect(event.runStatus).to.equal("Success");
            if (!keepOpen) openReceipt(event);
            return cy.wrap(event);
        });
    };

    const russian = selected === "update";
    before(() => cy.task("assistantFixture", russian ? { language: "ru" } : null, { log: false })
        .then((value) => { fixture = value; }));
    beforeEach(watchComposer);

    scenario("read", "shows only permitted ERP data to employees reading the same response", () => {
        cy.login(0);
        cy.visit(channel());
        const query = { operation: "get_document", parameters: { doctype: "Task", name: fixture.task, fields: ["project", "subject"] } };
        ask("Вызови dinext_query с параметрами " + JSON.stringify(query) + " и верни точный код проекта и тему задачи.", { keepOpen: true }).then((event) => {
            expect(event.queryRead).to.deep.equal({ project: fixture.project, subject: fixture.subject });
            expect(event.sharedContent).not.to.include(fixture.project).and.not.to.include(fixture.subject);
            cy.call(endpoint + "get_message_card", { message_id: event.reply }).then((view) => {
                expect(view.text).to.equal("");
                expect(view.records.some((record) => record.doctype === "Task"
                    && record.fields.project === fixture.project && record.fields.subject === fixture.subject)).to.equal(true);
            });
            revealCard(event).should("contain.text", fixture.project)
                .and("contain.text", fixture.subject)
                .invoke("text").then((visibleText) => {
                    const protectedText = visibleText.trim();
                    cy.screenshot("raven-authoritative-erp-card");
                    cy.login(1);
                    openReceipt(event);
                    message(event.reply).scrollIntoView();
                    message(event.reply).should("be.visible").and("not.contain.text", fixture.project)
                        .and("not.contain.text", fixture.subject).and("not.contain.text", protectedText);
                    message(event.reply).find(confirm).should("not.exist");
                    message(event.reply).rightclick();
                    cy.contains(actions, /^Reply$/).filter(":visible").last().click();
                    editor().closest("form").should("contain.text", "Assistant response")
                        .and("not.contain.text", fixture.project).and("not.contain.text", fixture.subject)
                        .and("not.contain.text", protectedText);
                });
        });
    });

    scenario("update", "rejects a proposed change and confirms a new one using the in-channel buttons", () => {
        cy.login(0);
        cy.visit(channel());
        const change = { operation: "update", doctype: "Task", name: fixture.task,
            values: { subject: fixture.proposed_subject } };
        const proposal = "Вызови dinext_propose с точными параметрами " + JSON.stringify(change) + " для подтверждения.";
        ask(proposal).then((event) => {
            checkOffer(event, change);
            decisionButton(event, /^(Decline|Отклонить)$/).click();
            cy.task("assistantActionStatus", event.actions[0]).should("eq", "Rejected");
            openReceipt(event);
            revealCard(event).find(confirm).should("not.exist");
        });
        cy.task("assistantTaskSubject").should("eq", fixture.subject);
        ask(proposal).then((event) => {
            cy.task("assistantTaskSubject").should("eq", fixture.subject);
            cy.intercept("POST", "**/api/method/" + endpoint + "decide_message_action").as("decision");
            checkOffer(event, change);
            decisionButton(event, /^(Confirm|Подтвердить|Подтвердите)$/).click();
            cy.wait("@decision").then(({ request, response }) => {
                expect(response.statusCode).to.equal(200);
                cy.task("assistantActionStatus", event.actions[0]).should("eq", "Applied");
                cy.task("assistantTaskSubject").should("eq", fixture.proposed_subject);
                openReceipt(event);
                revealCard(event).find("[role=status]").should("have.text", russian ? "Выполнено" : "Change applied");
                revealCard(event).find(confirm).should("not.exist");
                cy.screenshot("raven-applied-decision");
                const values = typeof request.body === "string"
                    ? Object.fromEntries(new URLSearchParams(request.body)) : request.body;
                cy.call(endpoint + "decide_message_action", values).its("status").should("eq", "Applied");
                cy.task("assistantTaskSubject").should("eq", fixture.proposed_subject);
            });
        });
    });

    scenario("chart", "opens a generated PNG through the protected card link", () => {
        cy.login(0);
        cy.visit(channel());
        const request = {
            mode: "chart",
            sources: { records: { doctype: "Task", fields: ["name", "progress"],
                filters: { project: fixture.project, name: fixture.task }, limit: 1 } },
            expression: JSON.stringify({ table: "records", x: "name", y: "progress", kind: "bar", title: "Raven QA" }),
        };
        ask("Вызови dinext_analyze с параметрами " + JSON.stringify(request) + " и приложи PNG.").then((event) => {
            cy.call(endpoint + "get_message_card", { message_id: event.reply }).then((view) => {
                expect(view.text).to.equal("");
                expect(view.files).to.have.length(1);
                expect(view.files[0].url).to.match(/^\/api\/method\/dinext_huf_raven\.cards\.download\?/);
                revealCard(event).contains("a", view.files[0].name).should("have.attr", "href", view.files[0].url);
                cy.request({ url: view.files[0].url, encoding: "binary" }).then(({ body }) => {
                    expect(body.slice(0, 8)).to.equal("\x89PNG\r\n\x1a\n");
                });
                cy.screenshot("raven-protected-chart");
            });
        });
    });


    scenario("race", "settles concurrent confirm and reject requests once", () => {
        cy.login(0);
        cy.visit(channel());
        const initialSubject = "Delete acceptance " + fixture.tag;
        const subject = "Concurrent decision QA " + fixture.tag;
        const change = { operation: "update", doctype: "Task", name: fixture.delete_task, values: { subject } };
        ask("Вызови dinext_propose с точными параметрами " + JSON.stringify(change) + " для подтверждения.").then((event) => {
            checkOffer(event, change);
            decisionButton(event, /^Confirm$/);
            cy.task("assistantRaceTaskSubject").should("eq", initialSubject);
            const payload = { message_id: event.reply, action_id: event.actions[0] };
            const responses = cy.window().then((win) => Promise.all(["confirm", "reject"].map(async (decision) => {
                const response = await win.fetch("/api/method/" + endpoint + "decide_message_action", {
                    method: "POST",
                    headers: { "Content-Type": "application/json", "X-Frappe-CSRF-Token": win.csrf_token },
                    body: JSON.stringify({ ...payload, decision }),
                });
                expect(response.status).to.equal(200);
                return (await response.json()).message.status;
            })));
            responses.then((statuses) => {
                expect(statuses.every((status) => ["Applied", "Rejected", "Applying", "Queued"].includes(status)))
                    .to.equal(true);
                cy.task("assistantActionStatus", event.actions[0]).then((finalStatus) => {
                    expect(finalStatus).to.be.oneOf(["Applied", "Rejected"]);
                    expect(statuses.filter((status) => ["Applied", "Rejected"].includes(status))
                        .every((status) => status === finalStatus)).to.equal(true);
                    openReceipt(event);
                    revealCard(event).find(confirm).should("not.exist");
                    cy.call(endpoint + "decide_message_action", { ...payload, decision: "reject" })
                        .its("status").should("eq", finalStatus);
                    cy.task("assistantRaceTaskSubject")
                        .should("eq", finalStatus === "Applied" ? subject : initialSubject);
                });
            });
        });
    });

    scenario("delete", "honors the fixture employee's native permission to delete a disposable Task", () => {
        cy.login(0);
        cy.visit(channel());
        const change = { operation: "delete", doctype: "Task", name: fixture.delete_task };
        cy.task("assistantDeleteTaskExists").should("eq", true);
        ask("Вызови dinext_propose с точными параметрами " + JSON.stringify(change) + " для подтверждения.").then((event) => {
            expect(event.proposalAttempts).to.deep.include(change);
            cy.task("assistantDeleteTaskExists").should("eq", true);
            if (!fixture.mayDeleteDisposable) {
                expect(event.actions).to.have.length(0);
                message(event.reply).scrollIntoView();
                message(event.reply).should("be.visible").find(confirm).should("not.exist");
                return;
            }
            cy.intercept("POST", "**/api/method/" + endpoint + "decide_message_action").as("deletion");
            checkOffer(event, change);
            decisionButton(event, /^(Confirm|Подтвердить|Подтвердите)$/).click();
            cy.wait("@deletion").then(({ request, response }) => {
                expect(response.statusCode).to.equal(200);
                cy.task("assistantActionStatus", event.actions[0]).should("eq", "Applied");
                cy.task("assistantDeleteTaskExists").should("eq", false);
                openReceipt(event);
                revealCard(event).find("[role=status]").should("have.text", russian ? "Выполнено" : "Change applied");
                revealCard(event).find(confirm).should("not.exist");
                cy.screenshot("raven-applied-decision");
                const values = typeof request.body === "string"
                    ? Object.fromEntries(new URLSearchParams(request.body)) : request.body;
                cy.call(endpoint + "decide_message_action", values).its("status").should("eq", "Applied");
                cy.task("assistantDeleteTaskExists").should("eq", false);
            });
        });
    });
});
