const corporate = Cypress.env("corporate");
const marker = corporate ? "Reply with DINEXT_OK. Acceptance scenario:" : "__TEST_SCENARIO__:TEST_TEXT";
const modelReply = corporate ? "DINEXT_OK" : "This is a deterministic TEST_TEXT response from the HUF test provider.";
const part = encodeURIComponent;
const actions = '[role="menuitem"], button';
const message = (id) => cy.get('[data-message-id="' + id + '"]');
const editor = () => cy.get('.ProseMirror[contenteditable="true"]').filter(":visible").last();

describe("Dinext assistant in Raven", () => {
    let fixture;
    const dm = (id) => "/raven/dm-channel/" + part(id);
    const channel = () => "/raven/" + part(fixture.workspace) + "/" + part(fixture.channel);
    const showUser = (index, url) => {
        cy.login(index);
        cy.visit(url);
    };
    const send = (text, addressed = false) => {
        if (addressed) {
            editor().click().type("@" + fixture.botLabel.split(" ").at(-1));
            cy.contains("button", fixture.botLabel).filter(":visible").last().click();
            editor().find('[data-type="userMention"]').should("have.attr", "data-id", fixture.bot);
        }
        // Avoid interpreting the deterministic provider's marker as Markdown.
        editor().click().then(($editor) => {
            $editor[0].ownerDocument.execCommand("insertText", false, addressed ? " " + text : text);
        });
        cy.get('button[aria-label="Send message"], button[aria-label="Send message silently"]').filter(":visible")
            .last().should("be.enabled").click();
        return cy.wait("@composerSend").then(({ response }) => {
            expect(response.statusCode).to.equal(200);
            return cy.task("assistantReceipt", { source: response.body.message.at(-1).name });
        });
    };
    const openAction = (id, name) => {
        message(id).rightclick();
        cy.contains(actions, name).filter(":visible").last().click();
    };
    const checkReply = (event, channelId, expected = modelReply) => {
        expect(event.replyChannel).to.equal(channelId);
        expect(event.notice).to.be.oneOf([null, ""]);
        expect(event.runStatus).to.equal("Success");
        expect(event.runProvider).to.equal(corporate ? "DinextYandexAI" : "test_provider");
        cy.reload();
        message(event.reply).contains(expected).should("be.visible");
    };

    before(() => cy.task("assistantFixture", null, { log: false }).then((value) => { fixture = value; }));
    beforeEach(() => {
        cy.intercept("POST", "**/api/method/raven.api.raven_message.send_message_with_attachments").as("composerSend");
    });

    it("delivers a response to the original DM", () => {
        showUser(0, dm(fixture.dms[0]));
        send(marker + " personal " + fixture.tag).then((event) => checkReply(event, fixture.dms[0]));
    });

    it("routes a real mention and native Reply through the shared channel", () => {
        showUser(0, channel());
        send(marker + " shared " + fixture.tag, true).then((initial) => {
            checkReply(initial, fixture.channel);
            openAction(initial.reply, /^Reply$/);
            send(marker + " native reply").then((reply) => {
                expect(reply.conversation).to.equal(initial.conversation);
                expect(reply.quoted).to.equal(initial.reply);
                expect(reply.run).not.to.equal(initial.run);
                checkReply(reply, fixture.channel);
            });
        });
    });

    for (const root of ["source", "reply"]) {
        it("continues in the thread opened from the " + root, () => {
            showUser(0, channel());
            send(marker + " start " + root + " thread", true).then((initial) => {
                checkReply(initial, fixture.channel);
                openAction(initial[root], /^Create thread$/);
                cy.location("pathname").should("include", "/thread/" + part(initial[root]));
                send(marker + " inside thread").then((first) => {
                    expect(first.conversation).not.to.equal(initial.conversation);
                    checkReply(first, initial[root]);
                    send(marker + " inside same thread").then((second) => {
                        expect(second.conversation).to.equal(first.conversation);
                        checkReply(second, initial[root]);
                    });
                });
            });
        });
    }

    it("keeps another employee's conversation separate in the same channel", () => {
        showUser(0, channel());
        send(marker + " employee one", true).then((first) => {
            checkReply(first, fixture.channel);
            showUser(1, channel());
            message(first.reply).contains(modelReply).should("be.visible");
            openAction(first.reply, /^Reply$/);
            send(marker + " employee two").then((second) => {
                expect(second.conversation).not.to.equal(first.conversation);
                checkReply(second, fixture.channel);
            });
        });
    });
});

const runCorporate = corporate ? describe : describe.skip;

runCorporate("Corporate assistant in the localhost QA channel", () => {
    const endpoint = "raven.api.conversation_extensions.";
    let fixture;
    const channel = () => "/raven/" + part(fixture.workspace) + "/" + part(fixture.channel);
    const card = "[data-testid=raven-message-card]";
    const confirm = "[data-testid=raven-action-confirm]";
    const reject = "[data-testid=raven-action-reject]";
    const send = () => {
        cy.get('button[aria-label="Send message"], button[aria-label="Send message silently"]').filter(":visible")
            .last().should("be.enabled").click();
        return cy.wait("@composerSend").then(({ response }) => {
            expect(response.statusCode).to.equal(200);
            return response.body.message.at(-1);
        });
    };
    const ask = (prompt) => {
        editor().click().type("@" + fixture.botLabel.split(" ").at(-1));
        cy.contains("button", fixture.botLabel).filter(":visible").last().click();
        editor().find('[data-type="userMention"]').should("have.attr", "data-id", fixture.bot);
        editor().then(($editor) => {
            $editor[0].ownerDocument.execCommand("insertText", false, " " + prompt);
        });
        return send().then((doc) => cy.task("assistantReceipt", { source: doc.name })).then((event) => {
            expect(event.replyChannel).to.equal(fixture.channel);
            expect(event.runProvider).to.equal("DinextYandexAI");
            expect(event.runStatus).to.equal("Success");
            cy.reload();
            return cy.wrap(event);
        });
    };

    before(() => cy.task("assistantFixture", null, { log: false }).then((value) => { fixture = value; }));
    beforeEach(() => {
        cy.intercept("POST", "**/api/method/raven.api.raven_message.send_message_with_attachments").as("composerSend");
    });

    it("shows only permitted ERP data to employees reading the same response", () => {
        cy.login(0);
        cy.visit(channel());
        ask("Call dinext_query with operation get_document, doctype Task, name "
            + fixture.task + ", fields [subject], and state its exact subject.").then((event) => {
            message(event.reply).find(card).contains(fixture.subject).should("be.visible");
            expect(event.sharedContent).not.to.include(fixture.subject);
            cy.login(1);
            cy.visit(channel());
            message(event.reply).should("be.visible").and("not.contain.text", fixture.subject);
            message(event.reply).find(confirm).should("not.exist");
            message(event.reply).rightclick();
            cy.contains(actions, /^Reply$/).filter(":visible").last().click();
            cy.contains("Assistant response").should("be.visible");
            cy.get("body").should("not.contain.text", fixture.subject);
        });
    });

    it("rejects a proposed change and confirms a new one using the in-channel buttons", () => {
        cy.login(0);
        cy.visit(channel());
        const proposal = "Use dinext_propose to update Task " + fixture.task + ". Set subject verbatim to: "
            + fixture.proposed_subject + ". Offer the approval without applying it.";
        ask(proposal).then((event) => {
            message(event.reply).find(reject).should("be.enabled").click();
            cy.task("assistantActionStatus", event.actions[0]).should("eq", "Rejected");
            cy.reload();
            message(event.reply).find(confirm).should("not.exist");
        });
        cy.task("assistantTaskSubject").should("eq", fixture.subject);
        ask(proposal).then((event) => {
            cy.task("assistantTaskSubject").should("eq", fixture.subject);
            cy.intercept("POST", "**/api/method/" + endpoint + "decide_message_action").as("decision");
            message(event.reply).find(confirm).should("be.enabled").click();
            cy.wait("@decision").then(({ request, response }) => {
                expect(response.statusCode).to.equal(200);
                cy.task("assistantActionStatus", event.actions[0]).should("eq", "Applied");
                cy.task("assistantTaskSubject").should("eq", fixture.proposed_subject);
                const values = typeof request.body === "string"
                    ? Object.fromEntries(new URLSearchParams(request.body)) : request.body;
                cy.call(endpoint + "decide_message_action", values).its("status").should("eq", "Applied");
                cy.task("assistantTaskSubject").should("eq", fixture.proposed_subject);
            });
        });
    });

    it("settles concurrent confirm and reject requests once", () => {
        cy.login(0);
        cy.visit(channel());
        const description = "Concurrent decision QA " + fixture.tag;
        ask("Use dinext_propose to update Task " + fixture.delete_task + ". Set description to "
            + description + ". Offer it for approval.").then((event) => {
            expect(event.actions).to.have.length(1);
            message(event.reply).find(confirm).should("be.enabled");
            cy.task("assistantRaceTaskDescription").should("eq", "");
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
                    cy.reload();
                    message(event.reply).find(confirm).should("not.exist");
                    cy.call(endpoint + "decide_message_action", { ...payload, decision: "reject" })
                        .its("status").should("eq", finalStatus);
                    cy.task("assistantRaceTaskDescription").then((actual) => {
                        if (finalStatus === "Applied") expect(actual).to.include(description);
                        else expect(actual).to.equal("");
                    });
                });
            });
        });
    });

    it("deletes a disposable Task only after explicit confirmation and reuses the receipt on replay", () => {
        cy.login(0);
        cy.visit(channel());
        ask("Use dinext_propose with operation delete, doctype Task and name "
            + fixture.delete_task + ". Offer the deletion for approval.").then((event) => {
            cy.task("assistantDeleteTaskExists").should("eq", true);
            cy.intercept("POST", "**/api/method/" + endpoint + "decide_message_action").as("deletion");
            message(event.reply).find(confirm).should("be.enabled").click();
            cy.wait("@deletion").then(({ request, response }) => {
                expect(response.statusCode).to.equal(200);
                cy.task("assistantActionStatus", event.actions[0]).should("eq", "Applied");
                cy.task("assistantDeleteTaskExists").should("eq", false);
                const values = typeof request.body === "string"
                    ? Object.fromEntries(new URLSearchParams(request.body)) : request.body;
                cy.call(endpoint + "decide_message_action", values).its("status").should("eq", "Applied");
                cy.task("assistantDeleteTaskExists").should("eq", false);
            });
        });
    });

    const testDictation = Cypress.env("corporateChatOnly") ? it.skip : it;
    testDictation("transcribes a real microphone stream into an editable draft and sends explicitly", () => {
        cy.login(0);
        cy.fixture("russian-dictation.wav", "base64").then((recording) => {
            cy.visit(channel(), {
                onBeforeLoad(win) {
                    // Supply synthetic audio at the microphone boundary. Raven still
                    // records, encodes and sends the draft to the configured provider.
                    win.navigator.mediaDevices.getUserMedia = async () => {
                        const audio = new win.AudioContext();
                        await audio.resume();
                        const bytes = Uint8Array.from(win.atob(recording), (char) => char.charCodeAt(0));
                        const data = await audio.decodeAudioData(bytes.buffer);
                        const destination = audio.createMediaStreamDestination();
                        const input = audio.createBufferSource();
                        input.buffer = data;
                        input.connect(destination);
                        input.start(audio.currentTime + 0.3);
                        input.onended = () => win.setTimeout(() => audio.close(), 2000);
                        return destination.stream;
                    };
                },
            });
        });
        const expected = /проверка связи/i;
        const draftPrefix = "Начало проверки. ";
        const trailer = " — исправлено";
        cy.intercept("POST", "**/api/method/" + endpoint + "transcribe_draft", (request) => {
            request.on("response", (response) => response.setDelay(8000));
        }).as("dictation");
        editor().click().type("@" + fixture.peerLabel.split(" ").at(-1));
        cy.contains("button", fixture.peerLabel).filter(":visible").last().click();
        editor().then(($editor) => {
            $editor[0].ownerDocument.execCommand("insertText", false, " " + draftPrefix);
        });
        cy.get("[data-testid=raven-dictation-start]").filter(":visible").click();
        cy.get("[data-testid=raven-dictation-stop]").filter(":visible").should("be.visible");
        // The synthetic microphone stream is a finite Russian WAV file.
        cy.wait(5600);
        cy.get("[data-testid=raven-dictation-stop]").filter(":visible").click();
        cy.get('a[href$="/dm-channel"]').filter(":visible").first().click();
        const other = "/raven/dm-channel/" + part(fixture.dms[0]);
        cy.get('a[href="' + other + '"]').filter(":visible").first().click();
        cy.location("pathname").should("eq", other);
        cy.wait("@dictation").then(({ response }) => {
            expect(response.statusCode).to.equal(200);
        });
        editor().should("not.contain.text", draftPrefix.trim()).invoke("text").should("not.match", expected);
        cy.go(-2);
        cy.location("pathname").should("eq", channel());
        editor().should("contain.text", draftPrefix.trim()).invoke("text").should("match", expected);
        editor().find('[data-type="userMention"]').should("have.attr", "data-id", fixture.peer);
        cy.get("@composerSend.all").should("have.length", 0);
        editor().type("{end}" + trailer);
        send().then((doc) => {
            expect(doc.content).to.match(expected).and.include(trailer);
            message(doc.name).contains(trailer).should("be.visible");
        });
    });
});
