import { part, message, editor, watchComposer, sendComposer } from "../support/raven_composer";

const run = Cypress.env("dms") ? describe : describe.skip;
run("Document answers in the corporate QA channel", () => {
    let fixture;
    const channel = () => "/raven/" + part(fixture.workspace) + "/" + part(fixture.channel);
    const card = (id) => message(id).find('[data-testid="raven-message-card"]', { timeout: 120000 }).first();
    const reference = () => "/app/dinext-document-revision/" + part(fixture.corpus.current);
    const visit = (path) => {
        cy.visit(path, {timeout: 240000, onBeforeLoad(win) {
            win.__assetFailures = [];
            win.addEventListener("error", (e) => {
                if (e.target?.src || e.target?.href) {
                    const url = new URL(e.target.src || e.target.href, win.location.href);
                    if (url.pathname.startsWith("/assets/raven/")) win.__assetFailures.push(url.pathname);
                }
            }, true);
        }});
        cy.window({log:false}).then((win) => {
            const files = win.performance.getEntriesByType("resource")
                .filter((entry) => new URL(entry.name).pathname.startsWith("/assets/raven/"));
            expect(win.__assetFailures).to.be.empty;
            expect(files.filter((file) => file.responseStatus >= 400)).to.be.empty;
            cy.task("assistantProgress", "Raven assets loaded " + files.length);
        });
        cy.get("[data-raven-editor] .ProseMirror", {timeout: 200000}).should("exist");
    };
    const visible = (id) => {
        message(id).first().scrollIntoView();
        card(id).should("be.visible").and("contain.text", fixture.code);
        card(id).find('a[href="' + reference() + '"]').scrollIntoView().should("be.visible").and("contain.text", "Кобальтовый маяк");
        card(id).find('a[href="' + reference() + '"]').focus().should("have.focus");
    };

    before(() => cy.task("assistantFixture", { language: "ru" }, { log: false }).then((value) => {
        fixture = value;
    }));
    beforeEach(watchComposer);

    it("answers a natural question with the effective DMS revision for both authorized readers", () => {
        cy.viewport(1220, 700);
        cy.login(0);
        visit(channel());
        editor().click().type("@" + fixture.botLabel.split(" ").at(-1));
        cy.contains("button", fixture.botLabel).filter(":visible").last().click();
        editor().find('[data-type="userMention"]').should("have.attr", "data-id", fixture.bot);
        editor().then(($editor) => {
            $editor[0].ownerDocument.execCommand("insertText", false, " " + fixture.question);
        });
        sendComposer().then((doc) => cy.task("assistantReceipt", { source: doc.name })).then((event) => {
            expect(event.replyChannel).to.equal(fixture.channel);
            expect(event.runStatus).to.equal("Success");
            expect(event.sharedContent).not.to.include(fixture.code).and.not.to.include(fixture.corpus.current);
            // Receiving the answer in the active channel and reopening it are separate guarantees.
            cy.get('[data-message-id="' + event.reply + '"]', { timeout: 90000 }).should("exist");
            visible(event.reply);
            cy.task("assistantProgress", "Live answer and verified link received before reopening");
            // Open the delivered message with the same permalink used in the ERP acceptance suite.
            visit(channel() + "?message_id=" + part(event.reply));
            visible(event.reply);
            cy.screenshot("raven-dms-author", { capture: "fullPage", scale: true });
            // Leave Raven before switching users so its pending requests cannot reset the next session.
            cy.visit("/login");
            cy.login(1);
            visit(channel() + "?message_id=" + part(event.reply));
            visible(event.reply);
            cy.screenshot("raven-dms-reader", { capture: "fullPage", scale: true });
            card(event.reply).find('a[href="' + reference() + '"]').invoke('removeAttr', 'target').click();
            cy.location("pathname").should("equal", reference());
            cy.window({log:false}).its("cur_frm.doc.name", { timeout: 180000, log: false }).should("equal", fixture.corpus.current);
            cy.window({log:false}).its("cur_frm.doc.title", {log:false}).should("contain", "Кобальтовый маяк");
        });
    });
});
