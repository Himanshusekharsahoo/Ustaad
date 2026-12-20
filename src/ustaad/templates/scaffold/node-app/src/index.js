function main() {
  return "{{ project_name }} is ready";
}

if (require.main === module) {
  console.log(main());
}

module.exports = { main };
