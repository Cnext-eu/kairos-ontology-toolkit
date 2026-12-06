// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 Cnext.eu
// Usage: xmla <dataSourceBase> <dataset> <role or "-"> ; token in env XMLA_TOKEN ; DAX (JSON string) per stdin line.
using System.Text.Json;
using Microsoft.AnalysisServices.AdomdClient;

var cs = $"Data Source={args[0]};Initial Catalog={args[1]};";
if (args[2] != "-") cs += $"Roles={args[2]};";
var tok = Environment.GetEnvironmentVariable("XMLA_TOKEN");
if (!string.IsNullOrEmpty(tok)) cs += "Password=" + tok + ";";
using var conn = new AdomdConnection(cs);
try { conn.Open(); Console.WriteLine("{\"ready\":true}"); }
catch (Exception ex)
{
    for (Exception? e = ex; e != null; e = e.InnerException)
        Console.Error.WriteLine("--- " + e.GetType().Name + ": " + e.Message.Split('\n')[0]);
    return 2;
}
string? line;
while ((line = Console.ReadLine()) != null)
{
    if (string.IsNullOrWhiteSpace(line)) continue;
    var dax = JsonSerializer.Deserialize<string>(line)!;
    try
    {
        using var cmd = new AdomdCommand(dax, conn);
        using var reader = cmd.ExecuteReader();
        var rows = new List<Dictionary<string, string?>>();
        while (reader.Read())
        {
            var row = new Dictionary<string, string?>();
            for (var i = 0; i < reader.FieldCount; i++)
                row[reader.GetName(i)] = reader.IsDBNull(i) ? null : Convert.ToString(reader.GetValue(i), System.Globalization.CultureInfo.InvariantCulture);
            rows.Add(row);
        }
        Console.WriteLine(JsonSerializer.Serialize(new { rows }));
    }
    catch (Exception ex) { Console.WriteLine(JsonSerializer.Serialize(new { error = ex.Message })); }
}
return 0;
