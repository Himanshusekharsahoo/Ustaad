const { app } = require("./app");

const port = Number(process.env.APP_PORT || 3000);
app.listen(port, "127.0.0.1", () => {
  console.log("{{ project_name }} listening on port " + port);
});
