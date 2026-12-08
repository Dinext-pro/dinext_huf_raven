import { part, message, editor, watchComposer, sendComposer } from "../support/raven_composer";

const runVoice = Cypress.env("corporate") && !Cypress.env("corporateChatOnly") ? describe : describe.skip;

runVoice("Corporate Raven dictation in the localhost QA channel", () => {
    const endpoint = "raven.api.conversation_extensions.";
    let fixture;
    const channel = () => "/raven/" + part(fixture.workspace) + "/" + part(fixture.channel);

    before(() => cy.task("assistantFixture", { language: "ru" }, { log: false }).then((value) => {
        expect(value.language).to.equal("ru");
        fixture = value;
    }));
    beforeEach(watchComposer);

    it("transcribes a real microphone stream into an editable draft and sends explicitly", () => {
        cy.login(0);
        cy.intercept("GET", "**/api/method/" + endpoint + "get_dictation_settings").as("speechSettings");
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
        cy.wait("@speechSettings").its("response.body.message.enabled").should("eq", true);
        const expected = /(?:проверка связи|голосовой ввод работает)/i;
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
        const workspacePath = "/raven/" + part(fixture.workspace);
        cy.get("a").filter((_, link) => link.pathname === workspacePath).filter(":visible").first().click();
        cy.get("a").filter((_, link) => link.pathname === channel()).filter(":visible").first().click();
        cy.location("pathname").should("eq", channel());
        editor().should("contain.text", draftPrefix.trim()).invoke("text").should("match", expected);
        editor().find('[data-type="userMention"]').should("have.attr", "data-id", fixture.peer);
        cy.get("@composerSend.all").should("have.length", 0);
        editor().type("{end}" + trailer);
        sendComposer().then((doc) => {
            expect(doc.content).to.match(expected).and.include(trailer);
            message(doc.name).contains(trailer).should("be.visible");
        });
    });
});
