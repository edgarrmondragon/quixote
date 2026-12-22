// SPDX-License-Identifier: MIT
// SQL that nests deeply either runs or fails with an error, also on a thread with a small
// stack. A crash of this program is the failure it looks for.
#include <cstdio>
#include <functional>
#include <memory>
#include <string>
#include <vector>

#include "check.h"
#include "quixote/adbc.h"
#include "quixote/error.h"
#include "quixote/sql.h"
#include "stack_guard.h"

#ifdef _WIN32
#include <process.h>

#include "win32.h"
#else
#include <pthread.h>
#endif

using namespace quixote;

namespace {
// What macOS gives a thread that a program starts. Sanitizers need larger frames.
constexpr size_t kSmallStack = detail::kFrameScale * 512 * 1024;
constexpr bool kSanitized = detail::kFrameScale > 1;

void OnSmallStack(std::function<void()> body) {
#ifdef _WIN32
  const auto run = [](void* f) -> unsigned { (*static_cast<std::function<void()>*>(f))(); return 0; };
  const auto thread = reinterpret_cast<HANDLE>(_beginthreadex(nullptr, unsigned{kSmallStack},
      static_cast<unsigned(__stdcall*)(void*)>(run), &body, STACK_SIZE_PARAM_IS_A_RESERVATION, nullptr));
  CHECK(thread);
  WaitForSingleObject(thread, INFINITE);
  CloseHandle(thread);
#else
  pthread_attr_t attributes;
  pthread_t thread;
  CHECK(pthread_attr_init(&attributes) == 0 && pthread_attr_setstacksize(&attributes, kSmallStack) == 0);
  const auto run = [](void* f) -> void* { (*static_cast<std::function<void()>*>(f))(); return nullptr; };
  CHECK(pthread_create(&thread, &attributes, run, &body) == 0);
  CHECK(pthread_join(thread, nullptr) == 0 && pthread_attr_destroy(&attributes) == 0);
#endif
}

std::string Repeat(std::string_view text, size_t n) {
  std::string out;
  for (size_t i = 0; i < n; ++i) out += text;
  return out;
}

// `each(i)` for i in [0, n), joined.
std::string Join(size_t n, std::string_view separator, const std::function<std::string(size_t)>& each) {
  std::string out;
  for (size_t i = 0; i < n; ++i) {
    if (i) out += separator;
    out += each(i);
  }
  return out;
}

struct Form {
  const char* name;
  std::function<std::string(size_t)> sql;
  size_t works;        // a size that has to run on the small stack
  size_t most = 1500;  // the largest to try, where a plan with many steps is slow
};

const std::vector<Form>& Forms() {
  static const std::vector<Form> forms = {
      {"add", [](size_t n) { return "SELECT 1" + Repeat(" + 1", n); }, 150},
      {"add in an aggregate", [](size_t n) { return "SELECT sum(k" + Repeat(" + 1", n) + ") FROM t"; }, 150},
      {"add in some groups", [](size_t n) { return "SELECT k" + Repeat(" + 1", n) + " AS x, count(*) FROM t GROUP BY 1 LIMIT 1"; }, 150},
      {"concat", [](size_t n) { return "SELECT 'a'" + Repeat(" || 'b'", n); }, 100},
      {"casts", [](size_t n) { return "SELECT k" + Repeat("::INTEGER::BIGINT", n / 2) + " FROM t"; }, 150},
      {"or", [](size_t n) { return "SELECT k FROM t WHERE " + Join(n + 1, " OR ", [](size_t i) { return "k = " + std::to_string(i); }); }, 5000},
      {"and", [](size_t n) { return "SELECT k FROM t WHERE " + Join(n + 1, " AND ", [](size_t i) { return "k <> " + std::to_string(i + 9); }); }, 900},
      {"case", [](size_t n) { return "SELECT CASE " + Join(n + 1, " ", [](size_t i) { return "WHEN k = " + std::to_string(i) + " THEN 1"; }) + " END FROM t"; }, 200},
      {"parentheses", [](size_t n) { return "SELECT " + Repeat("(", n) + "k" + Repeat(")", n) + " FROM t"; }, 20},
      {"calls", [](size_t n) { return "SELECT " + Repeat("abs(", n) + "k" + Repeat(")", n) + " FROM t"; }, 20},
      {"not", [](size_t n) { return "SELECT k FROM t WHERE " + Repeat("NOT ", n) + "k = 1"; }, 100},
      {"subqueries", [](size_t n) { return "SELECT " + Repeat("(SELECT ", n) + "1" + Repeat(")", n); }, 10},
      {"exists", [](size_t n) { return "SELECT k FROM t WHERE " + Repeat("EXISTS (SELECT 1 FROM t WHERE ", n) + "k = 1" + Repeat(")", n); }, 8},
      {"derived tables", [](size_t n) { return "SELECT k FROM " + Repeat("(SELECT k FROM ", n) + "t" + Repeat(") q", n); }, 20},
      {"union all", [](size_t n) { return Join(n + 1, " UNION ALL ", [](size_t) { return "SELECT k FROM t"; }); }, 100, 450},
      {"left join", [](size_t n) { return "SELECT count(*) FROM t a" + Join(n, "", [](size_t i) { const auto x = "a" + std::to_string(i); return " LEFT JOIN t " + x + " ON a.k = " + x + ".k"; }); }, 40, 200},
      {"concat arguments", [](size_t n) { return "SELECT concat(" + Join(n + 1, ", ", [](size_t) { return "'a'"; }) + ")"; }, 5000},
      {"rows of values", [](size_t n) { return "SELECT count(*) FROM (VALUES " + Join(n + 1, ", ", [](size_t i) { return "(abs(" + std::to_string(i) + "))"; }) + ") v"; }, 3000},
      {"cube", [](size_t n) { return "SELECT count(*) FROM t GROUP BY CUBE(" + Join(std::min<size_t>(n + 1, 10), ", ", [](size_t i) { return "k + " + std::to_string(i); }) + ")"; }, 10, 12},
      {"tables that read one another", [](size_t n) { return "WITH c0 AS (SELECT k FROM t)" + Join(n, "", [](size_t i) { return ", c" + std::to_string(i + 1) + " AS (SELECT coalesce(k, 1) AS k FROM c" + std::to_string(i) + ")"; }) + " SELECT k FROM c" + std::to_string(n); }, 2000},
      {"limits that read one another", [](size_t n) { return "WITH c0 AS (SELECT k FROM t)" + Join(n, "", [](size_t i) { return ", c" + std::to_string(i + 1) + " AS (SELECT k FROM c" + std::to_string(i) + " LIMIT 9)"; }) + " SELECT k FROM c" + std::to_string(n); }, 300, 200},
  };
  return forms;
}

constexpr size_t kSizes[] = {1, 5, 12, 20, 25, 30, 40, 60, 90, 120, 128, 129, 200, 300, 450, 700, 990, 1001, 1500};

// Whether an error is the one that a deep statement gets.
bool IsDepthError(std::string_view text) {
  return text.find("depth") != text.npos || text.find("deep") != text.npos;
}

// Runs every form at every size through `run`, which returns the error or an empty string.
void RunForms(const char* api, const std::function<std::string(const std::string&)>& run) {
  for (const auto& form : Forms()) {
    for (size_t size : kSizes) {
      if (size > form.most || (kSanitized && size > 150)) break;
      const auto error = run(form.sql(size));
      if (!error.empty() && !IsDepthError(error)) {
        std::fprintf(stderr, "%s, %s, size %zu: %s\n", api, form.name, size, error.c_str());
        CHECK(false);
      }
    }
    if (kSanitized) continue;  // How deep a statement can go depends on the size of the frames.
    if (const auto error = run(form.sql(form.works)); !error.empty()) {
      std::fprintf(stderr, "%s, %s must run at size %zu: %s\n", api, form.name, form.works, error.c_str());
      CHECK(false);
    }
  }
}

void SessionTest() {
  const auto runtime = Runtime::Make({.cpu_threads = 2});
  Session session(runtime);
  (void)session.Execute("CREATE TABLE t (k BIGINT); INSERT INTO t VALUES (1), (2), (3)");
  RunForms("session", [&](const std::string& sql) -> std::string {
    try {
      const Query query = session.Sql(sql);
      (void)query.Explain();
      (void)query.Collect();
      return {};
    } catch (const EngineError& e) {
      CHECK(e.code() == ErrorCode::Invalid);
      return e.what();
    }
  });
}

void AdbcTest() {
  AdbcDriver driver{};
  AdbcError error = ADBC_ERROR_INIT;
  AdbcDatabase db{};
  AdbcConnection connection{};
  CHECK(QuixoteAdbcDriverInit(ADBC_VERSION_1_1_0, &driver, &error) == ADBC_STATUS_OK);
  CHECK(driver.DatabaseNew(&db, &error) == ADBC_STATUS_OK);
  CHECK(driver.DatabaseSetOption(&db, "quixote.cpu_threads", "2", &error) == ADBC_STATUS_OK);
  CHECK(driver.DatabaseInit(&db, &error) == ADBC_STATUS_OK);
  CHECK(driver.ConnectionNew(&connection, &error) == ADBC_STATUS_OK);
  CHECK(driver.ConnectionInit(&connection, &db, &error) == ADBC_STATUS_OK);
  const auto run = [&](const std::string& sql) -> std::string {
    AdbcStatement statement{};
    ArrowArrayStream stream{};
    int64_t affected = 0;
    std::string message;
    const auto check = [&](AdbcStatusCode status) {
      if (status != ADBC_STATUS_OK) message = error.message ? error.message : "an error without a message";
      if (error.release) error.release(&error);
      error = ADBC_ERROR_INIT;
      return status == ADBC_STATUS_OK;
    };
    CHECK(check(driver.StatementNew(&connection, &statement, &error)));
    if (check(driver.StatementSetSqlQuery(&statement, sql.c_str(), &error)) &&
        check(driver.StatementExecuteQuery(&statement, &stream, &affected, &error)) && stream.release) {
      ArrowArray batch{};
      do {
        if (batch.release) batch.release(&batch);
        if (stream.get_next(&stream, &batch) != 0) message = stream.get_last_error(&stream);
      } while (message.empty() && batch.release);
    }
    if (stream.release) stream.release(&stream);
    CHECK(driver.StatementRelease(&statement, &error) == ADBC_STATUS_OK);
    return message;
  };
  CHECK(run("CREATE TABLE t (k BIGINT)").empty() && run("INSERT INTO t VALUES (1), (2), (3)").empty());
  RunForms("adbc", run);
  CHECK(driver.ConnectionRelease(&connection, &error) == ADBC_STATUS_OK);
  CHECK(driver.DatabaseRelease(&db, &error) == ADBC_STATUS_OK);
  if (driver.release) CHECK(driver.release(&driver, &error) == ADBC_STATUS_OK);
}

struct Node {
  explicit Node(int& count) : alive(count) { ++alive; }
  ~Node() { --alive; }
  int& alive;
  detail::TreePtr<Node> left, right;
};

void ReleaseTest() {
  int alive = 0;
  {
    detail::TreePtr<Node> root = std::make_shared<Node>(alive);
    for (int i = 0; i < 300'000; ++i) {
      auto parent = std::make_shared<Node>(alive);
      parent->right = std::make_shared<Node>(alive);
      (i % 2 ? parent->left : parent->right->left) = std::move(root);
      root = std::move(parent);
    }
    const detail::TreePtr<Node> shared = root->right;
    CHECK(alive == 600'001);
    root.reset();
    CHECK(alive >= 1 && shared.use_count() == 1);
  }
  CHECK(alive == 0);
}

void StackLeftTest() {
  // A system may round the size up or put its own data on the stack.
  const size_t left = detail::StackLeft();
  if (left > kSmallStack * 5 / 4 || left < kSmallStack / 2) std::fprintf(stderr, "%zu bytes of stack left\n", left);
  CHECK(left <= kSmallStack * 5 / 4 && left >= kSmallStack / 2);
  detail::CheckStack();
  bool thrown = false;
  try {
    detail::CheckStack(2 * kSmallStack / detail::kStackPerLevel);
  } catch (const EngineError& e) {
    thrown = e.code() == ErrorCode::Invalid && IsDepthError(e.what());
  }
  CHECK(thrown);
  CHECK(detail::DepthLimit(10) == 10 && detail::DepthLimit(1'000'000) < 1'000);
}
}  // namespace

int main() {
  OnSmallStack(StackLeftTest);
  OnSmallStack(ReleaseTest);
  OnSmallStack(SessionTest);
  OnSmallStack(AdbcTest);
  return 0;
}
