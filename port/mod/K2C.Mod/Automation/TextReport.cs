// SPDX-License-Identifier: AGPL-3.0-or-later
using System;
using System.Globalization;
using System.Text;
using UnityEngine;

namespace K2C.Mod.Automation
{
    /// <summary>
    /// The automation command <c>texts</c>: the game's world-space texts (TextMesh: the ghost's
    /// hints, banners, timers) that are active now, with what each holds and what draws it, and a
    /// look-up of one text id through the game's own <c>Language.Get</c>. It only reads; it is there
    /// to tell a text that is empty from one that is not drawn (the browser build above all).
    /// </summary>
    internal static class TextReport
    {
        private const int Limit = 80;

        public static void Register()
        {
            Extensions.Register("texts", (line, reply) =>
            {
                try
                {
                    reply(Fields(), null);
                }
                catch (Exception error)
                {
                    reply(null, "texts: " + error.GetType().Name + ": " + error.Message);
                }
                return true;
            });
        }

        private static string Fields()
        {
            var text = new StringBuilder(4096);
            text.Append("{\"language\":{");
            foreach (var id in new[] { "hintInsist0", "hintInsist1" })
            {
                string value;
                try { value = Language.Get(id); }
                catch (Exception error) { value = "<" + error.GetType().Name + ">"; }
                text.Append(Extensions.Quote(id)).Append(':').Append(Extensions.Quote(value ?? "<null>")).Append(',');
            }
            text.Length--;
            text.Append("},\"meshes\":[");
            var count = 0;
            foreach (var mesh in UnityEngine.Object.FindObjectsByType<TextMesh>(FindObjectsSortMode.None))
            {
                if (count++ >= Limit) break;
                var renderer = mesh.GetComponent<MeshRenderer>();
                var material = renderer != null ? renderer.sharedMaterial : null;
                var shader = material != null ? material.shader : null;
                var localized = mesh.GetComponent<LocalizedText>();
                var color = mesh.color;
                text.Append("{\"name\":").Append(Extensions.Quote(Path(mesh.transform)))
                    .Append(",\"text\":").Append(Extensions.Quote(Clip(mesh.text)))
                    .Append(",\"text_id\":").Append(Extensions.Quote(localized != null ? localized.textID ?? "" : ""))
                    .Append(",\"alpha\":").Append(Num(color.a))
                    .Append(",\"font\":").Append(Extensions.Quote(mesh.font != null ? mesh.font.name : ""))
                    .Append(",\"font_size\":").Append(mesh.fontSize.ToString(CultureInfo.InvariantCulture))
                    .Append(",\"character_size\":").Append(Num(mesh.characterSize))
                    .Append(",\"renderer\":").Append(renderer == null ? "null" : renderer.enabled ? "\"enabled\"" : "\"disabled\"")
                    .Append(",\"visible\":").Append(renderer != null && renderer.isVisible ? "true" : "false")
                    .Append(",\"material\":").Append(Extensions.Quote(material != null ? material.name : ""))
                    .Append(",\"shader\":").Append(Extensions.Quote(shader != null ? shader.name : ""))
                    .Append(",\"shader_supported\":").Append(shader != null && shader.isSupported ? "true" : "false")
                    .Append(",\"main_texture\":").Append(Extensions.Quote(material != null && material.mainTexture != null
                        ? material.mainTexture.name + " " + material.mainTexture.width + "x" + material.mainTexture.height
                          + " " + material.mainTexture.graphicsFormat : ""))
                    .Append(",\"layer\":").Append(mesh.gameObject.layer.ToString(CultureInfo.InvariantCulture))
                    .Append(",\"sorting\":").Append(Extensions.Quote(renderer != null ? renderer.sortingLayerName + "/" + renderer.sortingOrder : ""))
                    .Append(",\"position\":").Append(Extensions.Quote(mesh.transform.position.ToString("F2")))
                    .Append(",\"bounds\":").Append(Extensions.Quote(renderer != null ? renderer.bounds.size.ToString("F2") : ""))
                    .Append("},");
            }
            if (text[text.Length - 1] == ',') text.Length--;
            text.Append("]}");
            return text.ToString();
        }

        private static string Path(Transform transform)
        {
            var name = transform.name;
            for (var parent = transform.parent; parent != null && name.Length < 120; parent = parent.parent)
                name = parent.name + "/" + name;
            return name;
        }

        private static string Clip(string value) => value == null ? "" : value.Length > 80 ? value.Substring(0, 80) : value;

        private static string Num(float value) => value.ToString("0.###", CultureInfo.InvariantCulture);
    }
}
