import { part, actions, message, editor, watchComposer, sendComposer } from "../support/raven_composer";

const corporate = Cypress.env("corporate");
const marker = "__TEST_SCENARIO__:TEST_TEXT";
const routingPrompt = "Это проверка доставки текста. Ответь только DINEXT_OK. Не вызывай инструменты.";
const modelReply = corporate ? "DINEXT_OK" : "This is a deterministic TEST_TEXT response from the HUF test provider.";
describe("Dinext assistant in Raven", () => {
    let fixture;
    const dm = (id) => "/raven/dm-channel/" + part(id);
    const channel = () => "/raven/" + part(fixture.workspace) + "/" + part(fixture.channel);
    const showUser = (index, url) => {
        cy.login(index);
        cy.visit(url);
    };
    const send = (text, addressed = false, threadID, corporatePrompt = routingPrompt) => {
        if (addressed) {
            editor().click().type("@" + fixture.botLabel.split(" ").at(-1));
            cy.contains("button", fixture.botLabel).filter(":visible").last().click();
            editor().find('[data-type="userMention"]').should("have.attr", "data-id", fixture.bot);
        }
        // Avoid interpreting the deterministic provider's marker as Markdown.
        editor(Boolean(threadID)).click().then(($editor) => {
            const prompt = corporate ? corporatePrompt : text;
            $editor[0].ownerDocument.execCommand("insertText", false, addressed ? " " + prompt : prompt);
        });
        return sendComposer(Boolean(threadID)).then((source) => {
            if (threadID) expect(source.channel_id).to.equal(threadID);
            return cy.task("assistantReceipt", { source: source.name });
        });
    };
    const openAction = (id, name) => {
        message(id).scrollIntoView();
        message(id).rightclick();
        cy.contains(actions, name).filter(":visible").last().click();
    };
    const checkReply = (event, channelId, expected = modelReply) => {
        expect(event.replyChannel).to.equal(channelId);
        expect(event.notice).to.be.oneOf([null, ""]);
        expect(event.runStatus).to.equal("Success");
        expect(event.runProvider).to.equal(corporate ? "DinextYandexAI" : "test_provider");
        // Live corporate runs wait for delivery in the open conversation. The test provider also checks reopen.
        if (!corporate) cy.reload();
        message(event.reply).scrollIntoView();
        message(event.reply).contains(expected).should("be.visible");
    };

    before(() => cy.task("assistantFixture", null, { log: false }).then((value) => { fixture = value; }));
    beforeEach(watchComposer);

    it("delivers a response to the original DM", () => {
        showUser(0, dm(fixture.dms[0]));
        send(marker + " personal " + fixture.tag).then((event) => checkReply(event, fixture.dms[0]));
    });

    it("routes a real mention and native Reply through the shared channel", () => {
        showUser(0, channel());
        const code = "RAV" + fixture.tag.slice(0, 8).toUpperCase();
        const remember = "Запомни код этого разговора " + code + ". Пока ответь только DINEXT_OK без кода. Инструменты не вызывай.";
        send(marker + " shared " + fixture.tag, true, undefined, remember).then((initial) => {
            checkReply(initial, fixture.channel);
            openAction(initial.reply, /^Reply$/);
            const recall = "Какой код я попросил запомнить в предыдущем сообщении? Верни только сам код. Инструменты не вызывай.";
            send(marker + " native reply", false, undefined, recall).then((reply) => {
                expect(reply.conversation).to.equal(initial.conversation);
                expect(reply.quoted).to.equal(initial.reply);
                expect(reply.run).not.to.equal(initial.run);
                checkReply(reply, fixture.channel, corporate ? code : modelReply);
            });
        });
    });

    for (const root of ["source", "reply"]) {
        it("continues in the thread opened from the " + root, () => {
            showUser(0, channel());
            send(marker + " start " + root + " thread", true).then((initial) => {
                checkReply(initial, fixture.channel);
                cy.intercept("POST", "**/api/method/raven.api.threads.create_thread").as("createThread");
                openAction(initial[root], /^Create thread$/);
                cy.wait("@createThread").then(({ response }) => {
                    expect(response.statusCode).to.equal(200);
                    const created = response.body.message;
                    expect(created.thread_id).to.equal(initial[root]);
                    expect(created.channel_id).to.equal(fixture.channel);
                    cy.getCookie("user_id", { log: false }).then((cookie) => {
                        const self = created.members[decodeURIComponent(cookie.value)];
                        expect(self.is_admin).to.equal(1);
                        expect(self.channel_member_name).to.be.a("string").and.not.to.be.empty;
                    });
                });
                cy.location("pathname").should("include", "/thread/" + part(initial[root]));
                editor(true).should("be.visible");
                send(marker + " inside thread", false, initial[root]).then((first) => {
                    expect(first.conversation).not.to.equal(initial.conversation);
                    checkReply(first, initial[root]);
                    send(marker + " inside same thread", false, initial[root]).then((second) => {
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
            message(first.reply).scrollIntoView();
            message(first.reply).contains(modelReply).should("be.visible");
            openAction(first.reply, /^Reply$/);
            send(marker + " employee two").then((second) => {
                expect(second.conversation).not.to.equal(first.conversation);
                checkReply(second, fixture.channel);
            });
        });
    });
});
